"""OpenAI/Anthropic 调用、故障转移、流式与续写，从 _shared 拆出。"""
import asyncio
import json
import time
from dataclasses import dataclass
from typing import Awaitable, Callable
import httpx
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from app.core.httpclient import trust_env_for
from app.models.ai import LLMConfig
from app.services.llm_credentials import has_api_key, read_api_key
from app.services.llm_presets import preset_of as _preset, requires_key as _requires_key, resolve_base_url as _resolve_base_url
from .generation_state import USAGE_NOTE_SILENT, USAGE_NOTE_STREAM_UNSUPPORTED, _as_token, _record_usage

def _openai_headers(cfg: LLMConfig) -> dict:
    """OpenAI 兼容协议请求头。无 key 的本地推理（Ollama 等）不带 Authorization。"""
    headers = {
        "Content-Type": "application/json",
        "User-Agent": cfg.user_agent or "Prism/1.0",
    }
    api_key = read_api_key(cfg.api_key)
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"
    return headers


def _anthropic_headers(cfg: LLMConfig) -> dict:
    """Anthropic Messages 协议请求头。无 key 就不带（与 _openai_headers 同口径）。

    空 key 必须省掉整个头而非发 x-api-key: ：反代（cc-switch）收到空 x-api-key 会当"错 Key"直接 401，指不到真因。
    """
    headers = {
        "anthropic-version": "2023-06-01",
        "Content-Type": "application/json",
        "User-Agent": cfg.user_agent or "Prism/1.0",
    }
    api_key = read_api_key(cfg.api_key)
    if api_key:
        headers["x-api-key"] = api_key
    return headers


def _fallback_text(messages: list[dict], attempted: bool = False) -> str:
    """降级文案。两种成因分开说（否则正文会撒谎）：
    attempted=False 没有可用候选（没配 key/全停用）→ 让用户去加 Key；
    attempted=True 候选都试过没连上（地址不通/401/502/超时）→ Key 配了还说"未配置"是误诊。
    """
    last = messages[-1]["content"] if messages else ""
    if attempted:
        head = (
            "【本地降级模式】已配置的大模型都没能连上，下面不是模型的回答。\n\n"
            f"你刚才说：{last}\n\n"
            "请检查模型配置的 API 地址、Key 和本机网络（代理/防火墙），"
            "具体失败原因见下方诊断。"
        )
        return head
    return (
        "【本地降级模式】当前未配置可用的大模型 API Key，"
        "无法调用真实模型。\n\n"
        f"你刚才说：{last}\n\n"
        "请到「AI 生态 → Skills 市场 → 大模型配置」中添加 API Key 后重试。"
    )


def _cfg_usable(cfg: LLMConfig | None) -> bool:
    """配置是否可作为故障转移候选：存在、enabled、且（需 key 时有 key）。"""
    if not cfg:
        return False
    if getattr(cfg, "enabled", 1) == 0:  # enabled 列可能为 int 0/1
        return False
    if _requires_key(cfg) and not has_api_key(cfg.api_key):
        return False
    return True


async def _failover_candidates(
    db: AsyncSession, primary: LLMConfig | None
) -> list[LLMConfig]:
    """故障转移候选集（§3.1）。primary 起头，其余 enabled 且可用的按 priority 升序追加（同级默认优先、再按 id），去重。
    primary 不可用则不计入；全不可用时返回空列表交降级文案兜底。
    """
    # 其余 enabled 配置按用户排定的优先级升序；priority 相同再退回原有的 is_default/id 规则
    rows = await db.execute(
        select(LLMConfig)
        .where(LLMConfig.enabled == 1)
        .order_by(
            LLMConfig.priority.asc(),
            LLMConfig.is_default.desc(),
            LLMConfig.id.asc(),
        )
    )
    all_enabled = list(rows.scalars().all())

    candidates: list[LLMConfig] = []
    seen_ids: set[int] = set()

    if _cfg_usable(primary) and primary.id not in seen_ids:
        candidates.append(primary)
        seen_ids.add(primary.id)

    for c in all_enabled:
        if c.id in seen_ids:
            continue
        if _cfg_usable(c):
            candidates.append(c)
            seen_ids.add(c.id)
    return candidates


async def _call_llm_failover(
    db: AsyncSession,
    primary: LLMConfig | None,
    messages: list[dict],
    diag: dict | None = None,
    *,
    candidates: list[LLMConfig] | None = None,
    validate_reply: Callable[[str], None] | None = None,
    on_attempt: Callable[[dict], Awaitable[None]] | None = None,
    attempt_timeout_sec: float | None = None,
) -> tuple[str, LLMConfig | None]:
    """非流式调用带故障转移（§3.1）。逐候选调用，超时/失败自动切下一个，全部失败回本地降级。

    返回 (reply, used_cfg)；used_cfg 为 None 表示走了降级文案。
    diag 与流式那份同形（attempts/succeeded/model/usage），调用方据此走同一个 _reply_stats 落库，口径不漂。
    """
    attempts: list[dict] = []
    if diag is not None:
        diag.setdefault("attempts", attempts)
        attempts = diag["attempts"]

    def _note(cfg: LLMConfig, ok: bool, error: str = "") -> None:
        attempts.append(
            {"id": cfg.id, "name": cfg.name, "model": cfg.model,
             "provider": cfg.provider, "ok": ok, "error": error[:1200],
             "duration_ms": round((time.monotonic() - started) * 1000),
             "usage": attempt_diag.get("usage")}
        )

    if candidates is None:
        candidates = await _failover_candidates(db, primary)
    if diag is not None:
        diag["candidate_count"] = len(candidates)
    failures: list[str] = []

    for cfg in candidates:
        started = time.monotonic()
        attempt_diag: dict = {}
        if diag is not None:
            diag["current_model"] = {"id": cfg.id, "name": cfg.name, "model": cfg.model}
        if on_attempt is not None:
            await on_attempt(diag if diag is not None else {"attempts": attempts})
        try:
            call = _call_llm(cfg, messages, attempt_diag)
            reply = await asyncio.wait_for(call, timeout=attempt_timeout_sec) if attempt_timeout_sec else await call
            if not reply or not reply.strip():
                raise RuntimeError("模型返回空内容")
            if reply.startswith(("【模型调用失败】", "【本地降级模式】")):
                raise RuntimeError(reply)
            if validate_reply is not None:
                validate_reply(reply)
        except Exception as exc:  # noqa: BLE001
            error = f"模型调用超过 {attempt_timeout_sec:g} 秒" if isinstance(exc, asyncio.TimeoutError) and attempt_timeout_sec is not None else str(exc) or type(exc).__name__
            _note(cfg, False, error)
            failures.append(f"{cfg.name}({cfg.provider}): {error[:1200]}")
            if on_attempt is not None:
                await on_attempt(diag if diag is not None else {"attempts": attempts})
            continue
        _note(cfg, True)
        if diag is not None:
            diag.update(attempt_diag)
            diag["succeeded"] = cfg.name
            diag["model"] = cfg.model
            diag["config_id"] = cfg.id
        if on_attempt is not None:
            await on_attempt(diag if diag is not None else {"attempts": attempts})
        return reply, cfg

    # 全部候选失败 → 本地降级文案，附失败摘要便于排查
    if failures:
        summary = "\n".join(failures)
        return (
            _fallback_text(messages, attempted=True)
            + f"\n\n【已尝试 {len(failures)} 个供应商均失败，详情：】\n{summary}",
            None,
        )
    # 没有任何可用候选（没配 key 等）
    return _fallback_text(messages), None


@dataclass
class LLMToolRound:
    """One non-streaming model round with normalized tool calls."""

    text: str
    tool_calls: list[dict]
    assistant_message: dict
    used_cfg: LLMConfig | None


def _anthropic_tool_payload(messages: list[dict]) -> tuple[str | None, list[dict]]:
    system_parts: list[str] = []
    converted: list[dict] = []

    def append(role: str, content: object) -> None:
        if converted and converted[-1]["role"] == role and isinstance(content, list):
            previous = converted[-1]["content"]
            if isinstance(previous, list):
                previous.extend(content)
                return
        converted.append({"role": role, "content": content})

    for message in messages:
        role = message.get("role")
        if role == "system":
            system_parts.append(str(message.get("content") or ""))
        elif role == "tool":
            append(
                "user",
                [
                    {
                        "type": "tool_result",
                        "tool_use_id": message.get("tool_call_id"),
                        "content": str(message.get("content") or ""),
                        "is_error": bool(message.get("is_error")),
                    }
                ],
            )
        elif role == "assistant" and message.get("tool_calls"):
            blocks: list[dict] = []
            if message.get("content"):
                blocks.append({"type": "text", "text": str(message["content"])})
            for call in message.get("tool_calls") or []:
                fn = call.get("function") or {}
                try:
                    args = json.loads(fn.get("arguments") or "{}")
                except ValueError:
                    args = {}
                blocks.append(
                    {
                        "type": "tool_use",
                        "id": call.get("id"),
                        "name": fn.get("name"),
                        "input": args if isinstance(args, dict) else {},
                    }
                )
            append("assistant", blocks)
        elif role in {"user", "assistant"}:
            append(role, str(message.get("content") or ""))
    return "\n\n".join(system_parts) or None, converted


async def _call_llm_tool_round(
    cfg: LLMConfig,
    messages: list[dict],
    tools: list[dict],
    diag: dict | None = None,
) -> LLMToolRound:
    protocol = _preset(cfg).get("protocol", "openai")
    if protocol == "anthropic":
        system_text, anthropic_messages = _anthropic_tool_payload(messages)
        base = _resolve_base_url(cfg, "https://api.anthropic.com")
        url = f"{base}/v1/messages"
        body: dict = {
            "model": cfg.model,
            "max_tokens": _resolve_max_tokens(cfg) or _ANTHROPIC_DEFAULT_MAX_TOKENS,
            "messages": anthropic_messages,
            "tools": [
                {
                    "name": item["function"]["name"],
                    "description": item["function"].get("description") or "",
                    "input_schema": item["function"].get("parameters") or {},
                }
                for item in tools
            ],
        }
        if system_text:
            body["system"] = system_text
        async with httpx.AsyncClient(
            timeout=_LLM_TIMEOUT, trust_env=trust_env_for(base)
        ) as client:
            response = await client.post(url, headers=_anthropic_headers(cfg), json=body)
            _raise_for_upstream(response, url)
            data = response.json()
        _record_usage(diag, data.get("usage"), USAGE_NOTE_SILENT)
        text_parts: list[str] = []
        tool_calls: list[dict] = []
        for block in data.get("content") or []:
            if block.get("type") == "text":
                text_parts.append(str(block.get("text") or ""))
            elif block.get("type") == "tool_use":
                tool_calls.append(
                    {
                        "id": str(block.get("id") or ""),
                        "type": "function",
                        "function": {
                            "name": str(block.get("name") or ""),
                            "arguments": json.dumps(
                                block.get("input") if isinstance(block.get("input"), dict) else {},
                                ensure_ascii=False,
                            ),
                        },
                    }
                )
        text = "".join(text_parts)
        return LLMToolRound(
            text=text,
            tool_calls=tool_calls,
            assistant_message={"role": "assistant", "content": text, "tool_calls": tool_calls},
            used_cfg=cfg,
        )

    base = _resolve_base_url(cfg, "https://api.openai.com/v1")
    url = f"{base}/chat/completions"
    body = {
        "model": cfg.model,
        "messages": messages,
        "stream": False,
        "tools": tools,
        "tool_choice": "auto",
    }
    openai_max = _resolve_max_tokens(cfg)
    if openai_max is not None:
        body["max_tokens"] = openai_max
    async with httpx.AsyncClient(
        timeout=_LLM_TIMEOUT, trust_env=trust_env_for(base)
    ) as client:
        response = await client.post(url, headers=_openai_headers(cfg), json=body)
        _raise_for_upstream(response, url)
        data = response.json()
    _record_usage(diag, data.get("usage"), USAGE_NOTE_SILENT)
    message = ((data.get("choices") or [{}])[0].get("message") or {})
    text = str(message.get("content") or "")
    tool_calls = message.get("tool_calls") or []
    if not isinstance(tool_calls, list):
        tool_calls = []
    normalized = [call for call in tool_calls if isinstance(call, dict)]
    return LLMToolRound(
        text=text,
        tool_calls=normalized,
        assistant_message={"role": "assistant", "content": text, "tool_calls": normalized},
        used_cfg=cfg,
    )


async def _call_llm_tool_round_failover(
    db: AsyncSession,
    primary: LLMConfig | None,
    messages: list[dict],
    tools: list[dict],
    diag: dict | None = None,
) -> LLMToolRound:
    attempts: list[dict] = []
    if diag is not None:
        diag.setdefault("attempts", attempts)
        attempts = diag["attempts"]
    candidates = await _failover_candidates(db, primary)
    if diag is not None:
        diag["candidate_count"] = len(candidates)
    failures: list[str] = []
    for cfg in candidates:
        started = time.monotonic()
        attempt_diag: dict = {}
        try:
            result = await _call_llm_tool_round(cfg, messages, tools, attempt_diag)
            if not result.text.strip() and not result.tool_calls:
                raise RuntimeError("模型未返回正文或工具调用")
        except Exception as exc:  # noqa: BLE001
            error = f"{type(exc).__name__}: {exc}"
            attempts.append(
                {
                    "id": cfg.id,
                    "name": cfg.name,
                    "model": cfg.model,
                    "provider": cfg.provider,
                    "ok": False,
                    "error": error[:1200],
                    "duration_ms": round((time.monotonic() - started) * 1000),
                }
            )
            failures.append(f"{cfg.name}({cfg.provider}): {error}")
            continue
        attempts.append(
            {
                "id": cfg.id,
                "name": cfg.name,
                "model": cfg.model,
                "provider": cfg.provider,
                "ok": True,
                "error": "",
                "duration_ms": round((time.monotonic() - started) * 1000),
                "usage": attempt_diag.get("usage"),
            }
        )
        if diag is not None:
            diag.update(attempt_diag)
            diag["succeeded"] = cfg.name
            diag["model"] = cfg.model
            diag["config_id"] = cfg.id
        return result
    fallback = _fallback_text(messages, attempted=bool(failures))
    if failures:
        fallback += "\n\n【MCP 工具调用模型均失败】\n" + "\n".join(failures)
    return LLMToolRound(
        text=fallback,
        tool_calls=[],
        assistant_message={"role": "assistant", "content": fallback},
        used_cfg=None,
    )


# 分段超时：connect 短（地址错/网关不通 10 秒暴露），read 是块间空闲上限（不限整段生成、长回答不被腰斩）。
_LLM_TIMEOUT = httpx.Timeout(connect=10.0, read=60.0, write=30.0, pool=5.0)

# 上游响应体摘要上限：中转网关的报错通常带 request id，留够长度才能拿去找网关方对账。
_UPSTREAM_DETAIL_LIMIT = 400


class _UpstreamHTTPError(Exception):
    """上游返回 4xx/5xx —— 消息里必须带响应体。

    raise_for_status 抛的 HTTPStatusError 只写状态码与 URL、丢掉响应体，而网关真正的原因全在响应体里。
    status_code 单独留属性（别让调用方从消息正则抠数字，迟早抠到端口号或模型名里的数字）。
    """

    def __init__(self, message: str, status_code: int) -> None:
        super().__init__(message)
        self.status_code = status_code


def _raise_for_upstream(
    resp: httpx.Response, url: str, body: str | None = None
) -> None:
    """4xx/5xx 一律带响应体抛 _UpstreamHTTPError；2xx/3xx 什么都不做。

    流式响应必须由调用方先 await resp.aread() 把 body 读出来再传进来（否则 resp.text 抛 ResponseNotRead 盖住真错）。
    """
    if resp.status_code < 400:
        return
    detail = " ".join((body if body is not None else resp.text).split())
    raise _UpstreamHTTPError(
        f"上游返回 HTTP {resp.status_code}（{url}）"
        + (f"：{detail[:_UPSTREAM_DETAIL_LIMIT]}" if detail else ""),
        resp.status_code,
    )


_ANTHROPIC_DEFAULT_MAX_TOKENS = 2048


def _resolve_max_tokens(cfg: LLMConfig) -> int | None:
    """配置上的单轮生成上限。None = 未配置（Anthropic 用默认 2048，OpenAI 不传该字段）。非法值当未配置。"""
    raw = getattr(cfg, "max_tokens", None)
    if not isinstance(raw, int) or isinstance(raw, bool) or raw < 1:
        return None
    return raw

_CONTINUE_MAX_ROUNDS = 16
_CONTINUE_PROMPT = "请从断点处原样续写，不要重复已输出内容，不要加前言。"


def _hit_output_limit(reason: object) -> bool:
    """这一轮是不是因为输出上限被截断（还可以续写）。"""
    if not isinstance(reason, str):
        return False
    return reason.lower() in {"length", "max_tokens"}


def _add_token_counts(a: int | None, b: int | None) -> int | None:
    if a is None and b is None:
        return None
    return (a or 0) + (b or 0)


def _snapshot_usage(diag: dict | None) -> dict | None:
    raw = diag.get("usage") if diag else None
    return dict(raw) if isinstance(raw, dict) else None


def _merge_round_usage(diag: dict | None, previous: dict | None) -> None:
    """把本轮 usage 叠到此前各轮上。单轮 previous 为空时保持本轮原样。"""
    if diag is None or not previous:
        return
    current = diag.get("usage") if isinstance(diag.get("usage"), dict) else None
    if not current:
        diag["usage"] = previous
        diag.pop("usage_note", None)
        return
    diag["usage"] = {
        "prompt_tokens": _add_token_counts(
            previous.get("prompt_tokens"), current.get("prompt_tokens")
        ),
        "completion_tokens": _add_token_counts(
            previous.get("completion_tokens"), current.get("completion_tokens")
        ),
        "total_tokens": _add_token_counts(
            previous.get("total_tokens"), current.get("total_tokens")
        ),
    }
    diag.pop("usage_note", None)


def _continuation_messages(messages: list[dict], partial: str) -> list[dict]:
    return [
        *messages,
        {"role": "assistant", "content": partial},
        {"role": "user", "content": _CONTINUE_PROMPT},
    ]

async def _call_llm_once(
    cfg: LLMConfig, messages: list[dict], diag: dict | None = None
) -> tuple[str, bool]:
    """单轮非流式调用。返回 (正文, 是否因输出上限被截断)。"""
    protocol = _preset(cfg).get("protocol", "openai")

    try:
        if protocol == "anthropic":
            # Anthropic Messages API：把 OpenAI 风格的 system message 抽出来单独传
            system_parts = [m["content"] for m in messages if m.get("role") == "system"]
            user_msgs = [m for m in messages if m.get("role") in ("user", "assistant")]
            base = _resolve_base_url(cfg, "https://api.anthropic.com")
            url = f"{base}/v1/messages"
            headers = _anthropic_headers(cfg)
            body = {
                "model": cfg.model,
                "max_tokens": _resolve_max_tokens(cfg) or _ANTHROPIC_DEFAULT_MAX_TOKENS,
                "system": "\n\n".join(system_parts) if system_parts else None,
                "messages": [
                    {"role": m["role"], "content": m["content"]} for m in user_msgs
                ],
            }
            # system 为空时不传该字段
            if not body["system"]:
                body.pop("system")
            async with httpx.AsyncClient(
                timeout=_LLM_TIMEOUT, trust_env=trust_env_for(base)
            ) as client:
                resp = await client.post(url, headers=headers, json=body)
                _raise_for_upstream(resp, url)
                data = resp.json()
                _record_usage(diag, data.get("usage"), USAGE_NOTE_SILENT)
                text = "".join(
                    blk.get("text", "")
                    for blk in data.get("content", [])
                    if blk.get("type") == "text"
                )
                return text, _hit_output_limit(data.get("stop_reason"))
        else:
            # OpenAI 兼容协议
            base = _resolve_base_url(cfg, "https://api.openai.com/v1")
            url = f"{base}/chat/completions"
            body = {"model": cfg.model, "messages": messages, "stream": False}
            openai_max = _resolve_max_tokens(cfg)
            if openai_max is not None:
                body["max_tokens"] = openai_max
            async with httpx.AsyncClient(
                timeout=_LLM_TIMEOUT, trust_env=trust_env_for(base)
            ) as client:
                resp = await client.post(url, headers=_openai_headers(cfg), json=body)
                _raise_for_upstream(resp, url)
                data = resp.json()
                _record_usage(diag, data.get("usage"), USAGE_NOTE_SILENT)
                choice = (data.get("choices") or [{}])[0]
                text = ((choice.get("message") or {}).get("content")) or ""
                return text, _hit_output_limit(choice.get("finish_reason"))
    except _UpstreamHTTPError as exc:
        # 自家异常：消息本身已是完整可读原因，不要再套一层类名
        return f"【模型调用失败】{exc}", False
    except Exception as exc:  # noqa: BLE001
        return f"【模型调用失败】{type(exc).__name__}: {exc}", False


async def _call_llm(
    cfg: LLMConfig, messages: list[dict], diag: dict | None = None
) -> str:
    """调用 LLM（非流式）。按预设 protocol 分流：openai 走 /chat/completions（各兼容网关共用），
    anthropic 走 /v1/messages（system 单独传、max_tokens 必填）。需 key 未配时返回本地降级回复。
    成功时把上游 usage 记进 diag（§1.12c），没给只记 usage_note、不按字数估算。
    单轮因输出上限被截断时自动续写（上限 _CONTINUE_MAX_ROUNDS 轮）。
    """
    if not cfg or (_requires_key(cfg) and not has_api_key(cfg.api_key)):
        return _fallback_text(messages)

    collected: list[str] = []
    current = messages
    accumulated_usage: dict | None = None
    for round_i in range(_CONTINUE_MAX_ROUNDS):
        if round_i and diag is not None:
            diag.pop("usage", None)
            diag.pop("usage_note", None)
        text, truncated = await _call_llm_once(cfg, current, diag)
        _merge_round_usage(diag, accumulated_usage)
        accumulated_usage = _snapshot_usage(diag)
        if text.startswith("【模型调用失败】") or text.startswith("【本地降级模式】"):
            if not collected:
                return text
            return "".join(collected) + "\n" + text
        collected.append(text)
        if not truncated or not text:
            break
        current = _continuation_messages(messages, "".join(collected))
    return "".join(collected)

def _rejects_stream_options(exc: _UpstreamHTTPError) -> bool:
    """上游是不是"不认 stream_options"才 400 的。只认 400 + 报文点到该字段名，别的 400 原样上抛（否则吞掉真错误）。"""
    return exc.status_code == 400 and "stream_options" in str(exc)


async def _stream_anthropic(
    cfg: LLMConfig,
    messages: list[dict],
    diag: dict | None,
    round_state: dict | None = None,
):
    """Anthropic Messages API 的流式取块（含 usage 采集）。

    usage 分两处报：message_start 的 input_tokens（输入侧）、message_delta 的 output_tokens（输出侧、累计）。
    两半攒到最后一次性 _record_usage（中途记会被误读成总量）。stop_reason 记进 round_state["truncated"]。
    """
    system_parts = [m["content"] for m in messages if m.get("role") == "system"]
    user_msgs = [m for m in messages if m.get("role") in ("user", "assistant")]
    base = _resolve_base_url(cfg, "https://api.anthropic.com")
    url = f"{base}/v1/messages"
    headers = _anthropic_headers(cfg)
    body = {
        "model": cfg.model,
        "max_tokens": _resolve_max_tokens(cfg) or _ANTHROPIC_DEFAULT_MAX_TOKENS,
        "stream": True,
        "system": "\n\n".join(system_parts) if system_parts else None,
        "messages": [
            {"role": m["role"], "content": m["content"]} for m in user_msgs
        ],
    }
    if not body["system"]:
        body.pop("system")

    prompt_tokens: int | None = None
    completion_tokens: int | None = None
    stop_reason: str | None = None
    async with httpx.AsyncClient(
        timeout=_LLM_TIMEOUT, trust_env=trust_env_for(base)
    ) as client:
        async with client.stream("POST", url, headers=headers, json=body) as resp:
            if resp.status_code >= 400:
                _raise_for_upstream(
                    resp, url, (await resp.aread()).decode("utf-8", "replace")
                )
            async for line in resp.aiter_lines():
                if not line or not line.startswith("data:"):
                    continue
                data = line[len("data:"):].strip()
                if data == "[DONE]":
                    break
                try:
                    evt = json.loads(data)
                except Exception:  # noqa: BLE001
                    continue
                etype = evt.get("type")
                if etype == "message_start":
                    prompt_tokens = _as_token(
                        ((evt.get("message") or {}).get("usage") or {}).get(
                            "input_tokens"
                        )
                    )
                    start_reason = (evt.get("message") or {}).get("stop_reason")
                    if isinstance(start_reason, str) and start_reason:
                        stop_reason = start_reason
                elif etype == "message_delta":
                    reported = _as_token((evt.get("usage") or {}).get("output_tokens"))
                    if reported is not None:
                        completion_tokens = reported
                    delta = evt.get("delta") or {}
                    reason = delta.get("stop_reason") or evt.get("stop_reason")
                    if isinstance(reason, str) and reason:
                        stop_reason = reason
                elif etype in ("message", "message_stop"):
                    reason = (
                        evt.get("stop_reason")
                        or (evt.get("message") or {}).get("stop_reason")
                        or (evt.get("delta") or {}).get("stop_reason")
                    )
                    if isinstance(reason, str) and reason:
                        stop_reason = reason
                elif etype == "content_block_delta":
                    delta = evt.get("delta", {})
                    if delta.get("type") == "text_delta":
                        yield delta.get("text", "")

    _record_usage(
        diag,
        {"input_tokens": prompt_tokens, "output_tokens": completion_tokens},
        USAGE_NOTE_SILENT,
    )
    if round_state is not None:
        round_state["truncated"] = _hit_output_limit(stop_reason)


async def _stream_openai(
    cfg: LLMConfig,
    messages: list[dict],
    diag: dict | None,
    round_state: dict | None = None,
):
    """OpenAI 兼容协议的流式取块（含 usage 采集与降级重发）。

    usage 要额外索要（带 stream_options: {"include_usage": true}），但有兼容网关不认这字段而 400。
    计量不能把对话打死，故那时退一步重发不带它、把 usage_note 记成"上游不支持 stream_options"。
    重发安全：400 早于任何正文（yielded 那道闸保证已吐字的流不重发）。finish_reason 记进 round_state["truncated"]。
    """
    base = _resolve_base_url(cfg, "https://api.openai.com/v1")
    url = f"{base}/chat/completions"

    yielded = False
    finish_reason: str | None = None
    for include_usage in (True, False):
        body = {"model": cfg.model, "messages": messages, "stream": True}
        openai_max = _resolve_max_tokens(cfg)
        if openai_max is not None:
            body["max_tokens"] = openai_max
        if include_usage:
            body["stream_options"] = {"include_usage": True}
        finish_reason = None
        try:
            async with httpx.AsyncClient(
                timeout=_LLM_TIMEOUT, trust_env=trust_env_for(base)
            ) as client:
                async with client.stream(
                    "POST", url, headers=_openai_headers(cfg), json=body
                ) as resp:
                    if resp.status_code >= 400:
                        _raise_for_upstream(
                            resp, url, (await resp.aread()).decode("utf-8", "replace")
                        )
                    async for line in resp.aiter_lines():
                        if not line or not line.startswith("data:"):
                            continue
                        data = line[len("data:"):].strip()
                        if data == "[DONE]":
                            break
                        try:
                            evt = json.loads(data)
                        except Exception:  # noqa: BLE001
                            continue
                        # 收尾块：`choices` 为空、只有 `usage`（仅 include_usage 时才有）
                        if evt.get("usage") is not None:
                            _record_usage(diag, evt.get("usage"), USAGE_NOTE_SILENT)
                        choices = evt.get("choices") or []
                        if choices:
                            choice = choices[0]
                            reason = choice.get("finish_reason") or (
                                (choice.get("delta") or {}).get("finish_reason")
                            )
                            if isinstance(reason, str) and reason:
                                finish_reason = reason
                            piece = (choice.get("delta") or {}).get("content")
                            if piece:
                                yielded = True
                                yield piece
        except _UpstreamHTTPError as exc:
            if yielded or not include_usage or not _rejects_stream_options(exc):
                raise
            continue  # 上游不认 stream_options → 去掉它重发
        # 流正常结束却一个 usage 都没见到 = 计量有洞，如实标注而不是记三个 0。
        if diag is not None and not diag.get("usage"):
            diag["usage_note"] = (
                USAGE_NOTE_STREAM_UNSUPPORTED if not include_usage else USAGE_NOTE_SILENT
            )
        if round_state is not None:
            round_state["truncated"] = _hit_output_limit(finish_reason)
        return


async def _call_llm_stream(
    cfg: LLMConfig, messages: list[dict], diag: dict | None = None
):
    """流式调用 LLM，逐 token yield 文本增量（非阻塞）。取块细节拆到 _stream_anthropic / _stream_openai。

    需 key 未配时走降级文案、按标点切片模拟流式。单轮因输出上限被截断时自动续写（上限 _CONTINUE_MAX_ROUNDS 轮）。
    """
    if not cfg or (_requires_key(cfg) and not has_api_key(cfg.api_key)):
        for piece in _split_for_stream(_fallback_text(messages)):
            yield piece
        return

    protocol = _preset(cfg).get("protocol", "openai")
    stream_fn = _stream_anthropic if protocol == "anthropic" else _stream_openai
    collected: list[str] = []
    current = messages
    accumulated_usage: dict | None = None

    try:
        for round_i in range(_CONTINUE_MAX_ROUNDS):
            if round_i and diag is not None:
                diag.pop("usage", None)
                diag.pop("usage_note", None)
            round_state: dict = {"truncated": False}
            round_text: list[str] = []
            async for piece in stream_fn(cfg, current, diag, round_state):
                if piece:
                    round_text.append(piece)
                    yield piece
            _merge_round_usage(diag, accumulated_usage)
            accumulated_usage = _snapshot_usage(diag)
            text = "".join(round_text)
            if text.startswith("【模型调用失败】") or text.startswith("【本地降级模式】"):
                return
            collected.append(text)
            if not round_state.get("truncated") or not text:
                return
            current = _continuation_messages(messages, "".join(collected))
    except _UpstreamHTTPError as exc:
        yield f"\n【模型调用失败】{exc}"
    except Exception as exc:  # noqa: BLE001
        yield f"\n【模型调用失败】{type(exc).__name__}: {exc}"


def _is_bad_piece(p: str) -> bool:
    """首块是否代表调用失败/降级，应触发故障转移而非向客户端下发。"""
    return "【模型调用失败】" in p or "【本地降级模式】" in p


async def _call_llm_stream_failover(
    db: AsyncSession,
    primary: LLMConfig | None,
    messages: list[dict],
    diag: dict | None = None,
    *,
    fallback_on_all_failed: bool = True,
):
    """流式调用带故障转移（§3.1）。逐候选取首个有效 chunk（连接阶段），拿到正常首块即锁定该候选、yield 剩余；
    首块是失败/降级标记就切下一个；全挂才流式下发降级文案。

    首个正常 chunk 已 yield 后中段异常无法再转移（已输出），只能 yield 失败尾注。
    diag 逐候选登记尝试结果、锁定后置 diag["succeeded"]。fallback_on_all_failed=False 时全挂不吐降级文案（技能轮次用）。
    """
    attempts: list[dict] = []
    if diag is not None:
        diag.setdefault("attempts", attempts)
        attempts = diag["attempts"]

    def _note(cfg: LLMConfig, ok: bool, error: str = "") -> None:
        attempts.append(
            {"name": cfg.name, "provider": cfg.provider, "ok": ok, "error": error}
        )

    candidates = await _failover_candidates(db, primary)
    if diag is not None:
        diag["candidate_count"] = len(candidates)
    last_failure = ""

    for cfg in candidates:
        candidate_diag: dict = {}
        it = _call_llm_stream(cfg, messages, candidate_diag)
        try:
            first = await it.__anext__()
        except StopAsyncIteration:
            # 空 yield 直接结束（罕见）→ 视为成功但无内容，转下一个更安全
            _note(cfg, False, "未返回任何内容")
            continue
        except Exception as exc:  # noqa: BLE001
            last_failure = f"{cfg.name}({cfg.provider}): {type(exc).__name__}: {exc}"
            _note(cfg, False, f"{type(exc).__name__}: {exc}")
            continue

        if _is_bad_piece(first):
            last_failure = f"{cfg.name}({cfg.provider}): {first.strip()}"
            _note(cfg, False, first.strip().replace("【模型调用失败】", "").replace("【本地降级模式】", "") or "调用失败")
            # 把这个生成器里剩余的失败尾巴排空，避免泄漏
            async for _ in it:
                pass
            continue

        # 首块正常 → 锁定该候选，先下发首块再继续流
        _note(cfg, True)
        if diag is not None:
            diag.pop("usage", None)
            diag.pop("usage_note", None)
            diag.update(candidate_diag)
            diag["succeeded"] = cfg.name
            diag["model"] = cfg.model
        yield first
        try:
            async for piece in it:
                yield piece
        except Exception as exc:  # noqa: BLE001
            # 中段异常：已下发内容无法收回，只能附尾注
            if diag is not None:
                diag["mid_stream_error"] = f"{type(exc).__name__}: {exc}"
            yield f"\n【模型调用失败】{type(exc).__name__}: {exc}"
        if diag is not None:
            diag.update(candidate_diag)
        return  # 选中候选即结束，不继续下一个

    # 全部候选失败 → 流式下发降级文案
    # attempted 取决于到底有没有真试过：试过了还说"没配 Key"会把用户引到错的排查方向
    if not fallback_on_all_failed:
        return
    fb = _fallback_text(messages, attempted=bool(last_failure or attempts))
    if last_failure:
        fb += f"\n\n【已尝试所有供应商均失败，最后错误：{last_failure}】"
    for piece in _split_for_stream(fb):
        yield piece


def _split_for_stream(text: str) -> list[str]:
    """把降级文案按句号/逗号切片，模拟流式节奏。增量大小可控避免刷屏。"""
    pieces: list[str] = []
    buf = ""
    for ch in text:
        buf += ch
        if ch in "。.，,！!？?\n":
            pieces.append(buf)
            buf = ""
    if buf:
        pieces.append(buf)
    return pieces
