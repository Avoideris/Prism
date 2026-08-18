"""AI 生态 API：大模型配置 CRUD + 会话/消息 + 对话调用。"""
import asyncio
import ipaddress
import json
import os
import time
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import urlparse

import httpx
from fastapi import APIRouter, Depends, UploadFile
from fastapi.responses import StreamingResponse
from pydantic import BaseModel
from sqlalchemy import func, select, update as sa_update
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.v1.auth import get_current_user_dep
from app.config import settings
from app.core.exceptions import BadRequestError, NotFoundError
from app.core.paths import safe_filename, safe_join
from app.database import get_db
from app.models.ai import ChatMessage, ChatSession, LLMConfig, Skill, SkillArtifact
from app.models.system import User
from app.services.knowledge import build_rag_context, search_kb
from app.services.skill_runtime import execute_skill, find_executable_skill

router = APIRouter(prefix="/ai", tags=["AI 生态"])


def _set_generation_state(
    session: ChatSession,
    status: str,
    error: str | None = None,
) -> None:
    session.generation_status = status
    session.generation_error = error[:2000] if error else None
    if status == "processing":
        session.generation_started_at = datetime.now(timezone.utc)


async def _mark_generation_state(
    db: AsyncSession, session_id: int, status: str, error: str | None = None
) -> None:
    session = await db.get(ChatSession, session_id)
    if session is None:
        return
    _set_generation_state(session, status, error)
    await db.commit()


# 已派出的终态落库任务需要强引用，否则事件循环只持弱引用、可能被 GC 提前回收。
_FINALIZERS: set[asyncio.Task] = set()


async def _write_generation_terminal(
    session_id: int,
    status: str,
    error: str | None,
    partial_text: str | None = None,
) -> None:
    """用独立会话写入生成终态，可选一并保存已生成的部分内容。

    独立会话是关键：调用方的 session 可能正处在被取消/待回滚的中间态，复用它写不进去。
    """
    from app.database import async_session_maker

    async with async_session_maker() as db:
        try:
            session = await db.get(ChatSession, session_id)
            if session is None:
                return
            if partial_text:
                db.add(
                    ChatMessage(
                        session_id=session_id, role="assistant", content=partial_text
                    )
                )
            _set_generation_state(session, status, error)
            await db.commit()
        except Exception:  # noqa: BLE001  终态落库失败不能再往上抛，否则连日志都留不下
            await db.rollback()


def finalize_generation_detached(
    session_id: int,
    status: str,
    error: str | None = None,
    partial_text: str | None = None,
) -> None:
    """脱离当前任务写入生成终态——客户端断连场景下唯一能落库的方式。

    任务一旦进入取消态，同一任务里的**任何** await 都会立刻再抛 CancelledError，
    所以 ``except CancelledError: await db.commit()`` 这种写法永远落不了地，
    会话就永久停在 processing，直到 list_sessions 的看门狗按超时改判——
    这正是"模型调用超过 120 秒"那条误导性提示的来源。

    这里把写库派成事件循环上的独立任务：它与被取消的任务再无父子关系，
    调用方随后 re-raise 也不影响它跑完。不套 shield —— shield 是给"等待方"
    挡取消用的，此处无人 await，套上只会多一层 Future（且 create_task 只收协程）。
    """
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:  # 无运行中的事件循环（单测直调）：放弃，不炸调用方
        return
    task = loop.create_task(
        _write_generation_terminal(session_id, status, error, partial_text)
    )
    _FINALIZERS.add(task)
    task.add_done_callback(_FINALIZERS.discard)


def _diag_summary(diag: dict) -> str:
    """把候选尝试记录压成一行可读诊断（谁试了、结果如何）。"""
    attempts = diag.get("attempts") or []
    if not attempts:
        return ""
    parts = []
    for a in attempts:
        label = f"{a.get('name') or '未命名'}({a.get('provider') or '未知供应商'})"
        parts.append(f"{label} → {'已连接' if a.get('ok') else a.get('error') or '未知失败'}")
    return "；".join(parts)


def _generation_error_text(headline: str, diag: dict, collected: list[str]) -> str:
    """拼装写进 generation_error 的诊断串：结论 + 已产出量 + 逐候选结果。

    只陈述已知事实，不猜原因——用户要的是"具体输出有什么"，不是三条硬编码猜测。
    """
    bits = [headline, f"已生成 {sum(len(p) for p in collected)} 字"]
    summary = _diag_summary(diag)
    if summary:
        bits.append(f"供应商尝试：{summary}")
    return " | ".join(bits)


# ==================== 供应商预设 ====================
# protocol 决定走哪条调用分支：
# - "openai"    → /chat/completions（OpenAI 兼容，绝大多数国内外供应商与本地推理都属于这类）
# - "anthropic" → /v1/messages
# 新增 OpenAI 兼容供应商只需在此追加一条，_call_llm / _call_llm_stream 无需改动。
#
# auth_header / api_format 用于「按用户输入反查供应商」：用户只填了 base_url / api_key /
# 认证字段 / api 格式时，按下述标识匹配预设，套用对应 protocol 与兜底 base_url。
LLM_PROVIDER_PRESETS: list[dict] = [
    {
        "value": "openai",
        "label": "OpenAI",
        "protocol": "openai",
        "base_url": "https://api.openai.com/v1",
        "model_example": "gpt-4o",
        "requires_key": True,
        "auth_header": "bearer",  # Authorization: Bearer <key>
        "api_format": "chat/completions",
    },
    {
        "value": "claude",
        "label": "Claude（Anthropic）",
        "protocol": "anthropic",
        "base_url": "https://api.anthropic.com",
        "model_example": "claude-sonnet-4-20250514",
        "requires_key": True,
        "auth_header": "x-api-key",  # x-api-key: <key>
        "api_format": "v1/messages",
    },
    {
        "value": "deepseek",
        "label": "DeepSeek",
        "protocol": "openai",
        "base_url": "https://api.deepseek.com/v1",
        "model_example": "deepseek-chat",
        "requires_key": True,
        "auth_header": "bearer",
        "api_format": "chat/completions",
    },
    {
        "value": "qwen",
        "label": "通义千问（阿里云百炼）",
        "protocol": "openai",
        "base_url": "https://dashscope.aliyuncs.com/compatible-mode/v1",
        "model_example": "qwen-plus",
        "requires_key": True,
        "auth_header": "bearer",
        "api_format": "chat/completions",
    },
    {
        "value": "kimi",
        "label": "Kimi（Moonshot）",
        "protocol": "openai",
        "base_url": "https://api.moonshot.cn/v1",
        "model_example": "moonshot-v1-8k",
        "requires_key": True,
        "auth_header": "bearer",
        "api_format": "chat/completions",
    },
    {
        "value": "glm",
        "label": "智谱 GLM",
        "protocol": "openai",
        "base_url": "https://open.bigmodel.cn/api/paas/v4",
        "model_example": "glm-4-plus",
        "requires_key": True,
        "auth_header": "bearer",
        "api_format": "chat/completions",
    },
    {
        "value": "doubao",
        "label": "豆包（火山方舟）",
        "protocol": "openai",
        "base_url": "https://ark.cn-beijing.volces.com/api/v3",
        "model_example": "doubao-pro-32k（或接入点 ep-xxx）",
        "requires_key": True,
        "auth_header": "bearer",
        "api_format": "chat/completions",
    },
    {
        "value": "siliconflow",
        "label": "硅基流动",
        "protocol": "openai",
        "base_url": "https://api.siliconflow.cn/v1",
        "model_example": "Qwen/Qwen2.5-7B-Instruct",
        "requires_key": True,
        "auth_header": "bearer",
        "api_format": "chat/completions",
    },
    {
        "value": "openrouter",
        "label": "OpenRouter",
        "protocol": "openai",
        "base_url": "https://openrouter.ai/api/v1",
        "model_example": "openai/gpt-4o",
        "requires_key": True,
        "auth_header": "bearer",
        "api_format": "chat/completions",
    },
    {
        "value": "ollama",
        "label": "Ollama（本地）",
        "protocol": "openai",
        "base_url": "http://localhost:11434/v1",
        "model_example": "qwen2.5:7b",
        "requires_key": False,
        "auth_header": "bearer",
        "api_format": "chat/completions",
    },
    {
        "value": "custom",
        "label": "自定义 OpenAI 兼容网关",
        "protocol": "openai",
        "base_url": "",
        "model_example": "填网关支持的模型名",
        "requires_key": False,
        "auth_header": "bearer",
        "api_format": "chat/completions",
    },
]

_PRESETS_BY_VALUE = {p["value"]: p for p in LLM_PROVIDER_PRESETS}

# custom（兜底预设）的形态就是"通用形态"：bearer + chat/completions 绝大多数供应商都这样，
# 拿它去认某一家纯属瞎猜。反查时单独出现、成对出现都一律视为"没给出有效线索"。
_GENERIC_AUTH_HEADER = _PRESETS_BY_VALUE["custom"]["auth_header"]
_GENERIC_API_FORMAT = _PRESETS_BY_VALUE["custom"]["api_format"]


def _preset(cfg: LLMConfig | None) -> dict:
    """按 provider 取预设，未登记的 provider 视为 OpenAI 兼容。"""
    return _PRESETS_BY_VALUE.get((cfg.provider or "").lower() if cfg else "", {})


def _resolve_base_url(cfg: LLMConfig, fallback: str) -> str:
    """base_url 解析：配置里填了就用，否则取供应商预设，最后兜底官方地址。"""
    return (cfg.base_url or _preset(cfg).get("base_url") or fallback).rstrip("/")


def _requires_key(cfg: LLMConfig) -> bool:
    """本地推理/自建网关通常无需 api_key，缺 key 时不应误入降级模式。"""
    return _preset(cfg).get("requires_key", True)


def _host_of(base_url: str) -> str:
    """提取 base_url 的主机名（去掉 scheme/path），小写无端口——用于域名命中匹配。"""
    try:
        net = urlparse(base_url.strip())
    except ValueError:
        return ""
    # urlparse 对无 scheme 的 "api.x.com/v1" 会把 host 放进 path，兼容一下
    host = net.hostname or (net.path.split("/")[0] if net.path else "")
    return (host or "").lower()


def match_provider_by_input(
    base_url: str = "",
    api_key: str = "",
    auth_header: str = "",
    api_format: str = "",
) -> dict:
    """按用户输入反查供应商预设（§3.1 新能力）。

    匹配优先级：
      1. base_url 域名命中某预设的 base_url 主机 → 最可靠，直接套用该预设。
      2. api_key 前缀指纹命中（`sk-ant-` 是 Anthropic 官方 Key 形态）。
      3. auth_header + api_format 两标识联合命中（如 x-api-key + v1/messages → claude）。
      4. 仅 auth_header 或仅 api_format 单标识命中，且唯一时套用。
      5. 都命中不了 → 返回 OpenAI 兼容通用形态兜底（protocol=openai / chat/completions / bearer）。

    返回的是一个**预设副本**并附带 `matched_by` 说明命中依据，供前端提示或后端套用。
    api_key 只读前缀、不回显、不外发（真正的 Key 外发口子在探测端点，见 _remote_probe_values）。
    """
    bh = _host_of(base_url)
    ah = (auth_header or "").strip().lower()
    af = (api_format or "").strip().lower()

    # 1) base_url 域名命中
    if bh:
        for p in LLM_PROVIDER_PRESETS:
            if p["value"] == "custom":
                continue
            ph = _host_of(p["base_url"])
            if ph and (bh == ph or bh.endswith("." + ph) or ph.endswith("." + bh)):
                out = dict(p)
                out["matched_by"] = "base_url"
                return out

    # 2) api_key 前缀指纹：只认形态足够独特、不会误伤其它供应商的前缀
    if (api_key or "").strip().lower().startswith("sk-ant-"):
        out = dict(_PRESETS_BY_VALUE["claude"])
        out["matched_by"] = "api_key"
        return out

    # 3) auth_header + api_format 联合命中（两个都是通用形态时不算线索，否则会把
    #    自建 OpenAI 兼容网关误判成 OpenAI 官方——连 base_url 都会被套成官方地址）
    if ah and af and not (ah == _GENERIC_AUTH_HEADER and af == _GENERIC_API_FORMAT):
        for p in LLM_PROVIDER_PRESETS:
            if p["value"] == "custom":
                continue
            if p["auth_header"] == ah and p["api_format"] == af:
                out = dict(p)
                out["matched_by"] = "auth+format"
                return out

    # 4) 单标识唯一命中
    if ah and ah != _GENERIC_AUTH_HEADER:  # bearer 太通用，不单独用它命中
        hits = [p for p in LLM_PROVIDER_PRESETS if p["value"] != "custom" and p["auth_header"] == ah]
        if len(hits) == 1:
            out = dict(hits[0])
            out["matched_by"] = "auth_header"
            return out
    if af and af != _GENERIC_API_FORMAT:  # chat/completions 太通用，不单独命中
        hits = [p for p in LLM_PROVIDER_PRESETS if p["value"] != "custom" and p["api_format"] == af]
        if len(hits) == 1:
            out = dict(hits[0])
            out["matched_by"] = "api_format"
            return out

    # 5) 兜底：OpenAI 兼容通用形态
    fallback = dict(_PRESETS_BY_VALUE["custom"])
    fallback["value"] = "custom"
    fallback["matched_by"] = "fallback"
    return fallback


class ProviderMatchIn(BaseModel):
    base_url: str = ""
    api_key: str = ""  # 仅读前缀指纹（sk-ant- → Anthropic），不回显、不外发
    auth_header: str = ""  # "bearer" / "x-api-key"
    api_format: str = ""  # "chat/completions" / "v1/messages"


# ==================== 大模型配置 ====================
class LLMConfigBaseIn(BaseModel):
    name: str
    provider: str  # openai / claude / deepseek
    model: str
    base_url: str
    user_agent: str | None = None
    usage_query_enabled: bool = False
    enabled: bool = True
    is_default: bool = False
    # 故障转移优先级：小的先试。老前端不传时保持 100，行为与加字段前一致。
    priority: int = 100


class LLMConfigCreateIn(LLMConfigBaseIn):
    api_key: str


class LLMConfigUpdateIn(LLMConfigBaseIn):
    api_key: str | None = None


class LLMConfigOut(BaseModel):
    id: int
    name: str
    provider: str
    model: str
    base_url: str | None
    user_agent: str | None
    usage_query_enabled: bool
    enabled: bool
    is_default: bool
    priority: int = 100
    # 安全：不返回明文 key，只返回是否已配置
    has_key: bool = False

    class Config:
        from_attributes = True


def _to_llm_out(c: LLMConfig) -> dict:
    return {
        "id": c.id,
        "name": c.name,
        "provider": c.provider,
        "model": c.model,
        "base_url": c.base_url,
        "user_agent": c.user_agent,
        "usage_query_enabled": bool(c.usage_query_enabled),
        "enabled": c.enabled,
        "is_default": c.is_default,
        "priority": c.priority if c.priority is not None else 100,
        "has_key": bool(c.api_key),
    }


class LLMRemoteProbeIn(BaseModel):
    config_id: int | None = None
    provider: str = "custom"
    base_url: str
    api_key: str | None = None
    user_agent: str | None = None
    usage_query_enabled: bool = False


def _validated_remote_base(base_url: str) -> str:
    value = base_url.strip().rstrip("/")
    parsed = urlparse(value)
    if parsed.scheme not in {"http", "https"} or not parsed.netloc:
        raise BadRequestError("API 地址必须是有效的 http/https URL")
    return value


def _clean_user_agent(value: str | None) -> str | None:
    cleaned = (value or "").strip()
    if "\r" in cleaned or "\n" in cleaned:
        raise BadRequestError("User-Agent 不能包含换行符")
    return cleaned or None


_DEFAULT_PORTS = {"http": 80, "https": 443}


def _origin_of(url: str) -> tuple[str, str, int] | None:
    """(scheme, host, port) 三元组；端口按 scheme 补默认值，便于同源比较。"""
    try:
        p = urlparse((url or "").strip())
    except ValueError:
        return None
    host = (p.hostname or "").lower()
    if p.scheme not in _DEFAULT_PORTS or not host:
        return None
    try:
        port = p.port or _DEFAULT_PORTS[p.scheme]
    except ValueError:  # 端口写成非数字
        return None
    return p.scheme, host, port


def _same_remote_origin(candidate: str, stored: str) -> bool:
    """探测目标是否就是这条配置自己的地址（主机与端口必须完全一致）。

    路径可以不同（补 /v1 之类是正常的）；scheme 只放行 http→https 这一个方向的升级，
    且升级要求两侧都在各自默认端口上（与 httpx is_https_redirect 同口径）。反向降级
    绝不放行——那会把 Key 明文发出去。
    """
    a, b = _origin_of(candidate), _origin_of(stored)
    if not a or not b:
        return False
    if a[1] != b[1]:  # 主机不同（含子域、同名后缀域）一律不算同源
        return False
    if a[0] == b[0]:
        return a[2] == b[2]
    return (a[0], a[2], b[0], b[2]) == ("https", 443, "http", 80)


async def _remote_probe_values(
    data: LLMRemoteProbeIn, db: AsyncSession
) -> tuple[str, str, str, str]:
    cfg = await db.get(LLMConfig, data.config_id) if data.config_id else None
    if data.config_id and not cfg:
        raise NotFoundError("配置不存在")

    base_url = _validated_remote_base(data.base_url or (cfg.base_url if cfg else ""))
    requested_key = (data.api_key or "").strip()
    api_key = requested_key or ((cfg.api_key if cfg else "") or "").strip()
    if not api_key:
        raise BadRequestError("API Key 不能为空")
    # 复用库里已存的 Key 时，只允许探测这条配置自己的地址。
    # 已存 Key 从不回显（列表只给 has_key），但探测会把它塞进请求头发给调用方指定的
    # base_url——不锁同源，任何登录用户都能把别人存的 Key 探测到自己的收集端点上去。
    # 想换地址探测就自己带 Key：能提供 Key 的人本来就知道 Key，不构成泄露。
    if not requested_key and not _same_remote_origin(base_url, cfg.base_url if cfg else ""):
        raise BadRequestError(
            "使用已保存的 API Key 时只能探测该配置自身的 API 地址；换成其他地址请一并填写 API Key"
        )
    provider = (data.provider or (cfg.provider if cfg else "custom")).strip().lower()
    user_agent = _clean_user_agent(
        data.user_agent or (cfg.user_agent if cfg else None)
    ) or "Prism/1.0"
    return base_url, api_key, provider, user_agent


def _remote_probe_headers(provider: str, api_key: str, user_agent: str) -> dict:
    headers = {"Accept": "application/json", "User-Agent": user_agent}
    protocol = _PRESETS_BY_VALUE.get(provider, {}).get("protocol", "openai")
    if protocol == "anthropic":
        headers["x-api-key"] = api_key
        headers["anthropic-version"] = "2023-06-01"
    else:
        headers["Authorization"] = f"Bearer {api_key}"
    return headers


_MAX_PROBE_REDIRECTS = 3
_LOCAL_HOST_SUFFIXES = (".local", ".localhost", ".internal")


def _is_local_host(host: str) -> bool:
    """本机 / 内网地址？用于决定探测要不要绕开系统代理。"""
    if not host:
        return False
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        return host == "localhost" or host.endswith(_LOCAL_HOST_SUFFIXES)
    return ip.is_loopback or ip.is_private or ip.is_link_local


async def _probe_get(
    client: httpx.AsyncClient, url: str, headers: dict
) -> httpx.Response:
    """带 Key 的 GET：跳转自己跟，且不许跨源跳。

    httpx 自动跟跳转时只剥 Authorization，不认识 x-api-key（Anthropic 形态）——
    远端一个 302 就能把 Key 带去别的域名，同源校验也就白做了。这里改成自己跟：
    同源跳转（含 http→https 升级）正常跟，跨源直接停下报错；真要探那个域名，
    让用户把 base_url 填成它、Key 自己带。
    """
    current = url
    for _ in range(_MAX_PROBE_REDIRECTS + 1):
        response = await client.get(current, headers=headers)
        target = str(response.next_request.url) if response.next_request else ""
        if not target:
            return response
        if not _same_remote_origin(target, current):
            raise BadRequestError(
                f"远端接口跳转到了其它站点（{urlparse(target).netloc or target}），"
                "已中止以免 API Key 外发"
            )
        current = target
    raise BadRequestError("远端接口跳转次数过多")


async def _get_first_remote_json(
    urls: list[str], headers: dict
) -> tuple[str, object]:
    failures: list[str] = []
    # 本机/内网网关（Ollama、vLLM、one-api 之类自建的）不能走系统代理：Windows 的系统代理
    # 设置会把 127.0.0.1 一起代走，httpx 又不认 OS 的 proxy_bypass，用户只能看到一个莫名的
    # 502。这类地址直连——OS 自己的 bypass 规则本来也说该直连。
    direct = _is_local_host(_host_of(next((u for u in urls if u), "")))
    async with httpx.AsyncClient(
        timeout=20, follow_redirects=False, trust_env=not direct
    ) as client:
        for url in dict.fromkeys(url for url in urls if url):
            try:
                response = await _probe_get(client, url, headers)
            except httpx.RequestError as exc:
                failures.append(f"{url}: {type(exc).__name__}")
                continue
            if response.status_code in {404, 405}:
                failures.append(f"{url}: HTTP {response.status_code}")
                continue
            if not response.is_success:
                detail = response.text[:300].strip()
                raise BadRequestError(
                    f"远端接口请求失败：HTTP {response.status_code}"
                    + (f"，{detail}" if detail else "")
                )
            try:
                return url, response.json()
            except ValueError as exc:
                raise BadRequestError("远端接口未返回 JSON 数据") from exc
    raise BadRequestError(
        "远端 API 未提供兼容接口" + (f"（{'；'.join(failures)}）" if failures else "")
    )


def _extract_remote_models(payload: object) -> list[str]:
    items: object = payload
    if isinstance(payload, dict):
        items = (
            payload.get("data")
            or payload.get("models")
            or payload.get("result")
            or []
        )
    if isinstance(items, dict):
        items = items.get("data") or items.get("models") or list(items.values())
    if not isinstance(items, list):
        return []

    model_ids: list[str] = []
    for item in items:
        if isinstance(item, str):
            model_id = item
        elif isinstance(item, dict):
            model_id = item.get("id") or item.get("model") or item.get("name")
        else:
            model_id = None
        if isinstance(model_id, str) and model_id.strip():
            model_ids.append(model_id.strip())
    return sorted(dict.fromkeys(model_ids), key=str.lower)


def _usage_urls(base_url: str, provider: str) -> list[str]:
    without_v1 = base_url[:-3] if base_url.lower().endswith("/v1") else base_url
    provider_paths = {
        "deepseek": [f"{without_v1}/user/balance"],
        "openrouter": [f"{base_url}/auth/key"],
        "kimi": [f"{base_url}/users/me/balance"],
        "siliconflow": [f"{base_url}/user/info"],
    }
    return provider_paths.get(
        provider,
        [f"{base_url}/usage", f"{without_v1}/usage"],
    )


def _usage_summary(payload: object) -> dict:
    if not isinstance(payload, dict):
        return {}
    nested = payload.get("data")
    source = nested if isinstance(nested, dict) else payload
    keys = (
        "usage",
        "used",
        "total_usage",
        "limit",
        "limit_remaining",
        "remaining",
        "balance",
        "available_balance",
        "total_balance",
        "currency",
        "is_available",
    )
    return {key: source[key] for key in keys if key in source}


@router.get("/llm-providers")
async def list_llm_providers(_: User = Depends(get_current_user_dep)):
    """可选供应商预设：前端下拉选项 + 默认 base_url / 模型示例 / 是否必填 key。

    新增 OpenAI 兼容供应商只需改 LLM_PROVIDER_PRESETS，前端自动跟随。
    """
    return {"code": 200, "message": "success", "data": LLM_PROVIDER_PRESETS}


@router.post("/llm-providers/match")
async def match_provider(
    data: ProviderMatchIn, _: User = Depends(get_current_user_dep)
):
    """按用户输入反查供应商预设（§3.1 新能力）。

    用户仅填 base_url / api_key / 认证字段 / api 格式时，反查匹配并套用对应预设；
    匹配不到返回 OpenAI 兼容通用形态兜底。返回体含 `matched_by` 说明命中依据。
    """
    matched = match_provider_by_input(
        base_url=data.base_url,
        api_key=data.api_key,
        auth_header=data.auth_header,
        api_format=data.api_format,
    )
    return {"code": 200, "message": "success", "data": matched}


@router.get("/llm-configs")
async def list_llm_configs(
    _: User = Depends(get_current_user_dep), db: AsyncSession = Depends(get_db)
):
    """大模型配置列表（不返回明文 api_key）。

    排序刻意与 `_failover_candidates` 逐字一致（priority asc → is_default desc → id asc）：
    配置页表格和顶栏下拉都把行号当作"故障转移第几个尝试"展示，两边规则一旦分叉，
    同 priority 的配置在 UI 上的次序就会与实际尝试次序不符——序号会撒谎。
    """
    result = await db.execute(
        select(LLMConfig).order_by(
            LLMConfig.priority.asc(),
            LLMConfig.is_default.desc(),
            LLMConfig.id.asc(),
        )
    )
    return {
        "code": 200,
        "message": "success",
        "data": [_to_llm_out(c) for c in result.scalars().all()],
    }


class LLMReorderIn(BaseModel):
    ids: list[int]  # 按目标顺序排列的配置 id


@router.post("/llm-configs/reorder")
async def reorder_llm_configs(
    data: LLMReorderIn,
    _: User = Depends(get_current_user_dep),
    db: AsyncSession = Depends(get_db),
):
    """按传入顺序重排故障转移优先级。

    一次请求写完整个顺序，而不是让前端为"上移一格"发两条 PUT——后者中间失败会留下
    两个配置同优先级的半成品状态。步长 10，便于以后在中间插入。
    """
    if not data.ids:
        raise BadRequestError("ids 不能为空")
    rows = await db.execute(select(LLMConfig).where(LLMConfig.id.in_(data.ids)))
    by_id = {c.id: c for c in rows.scalars().all()}
    missing = [i for i in data.ids if i not in by_id]
    if missing:
        raise NotFoundError(f"配置不存在：{missing}")
    for index, cfg_id in enumerate(data.ids):
        by_id[cfg_id].priority = (index + 1) * 10
    await db.commit()
    return {
        "code": 200,
        "message": "顺序已保存",
        "data": [{"id": i, "priority": (n + 1) * 10} for n, i in enumerate(data.ids)],
    }


@router.post("/llm-configs/{cfg_id}/set-default")
async def set_default_llm_config(
    cfg_id: int,
    _: User = Depends(get_current_user_dep),
    db: AsyncSession = Depends(get_db),
):
    """一键把某个配置设为默认（顶栏快速切换用）。

    单独开端点而不复用 PUT：快速切换只想改一个布尔位，PUT 要求带全量字段
    （name/provider/model/base_url），顶栏那点上下文凑不出来，也容易误覆盖。
    """
    cfg = await db.get(LLMConfig, cfg_id)
    if not cfg:
        raise NotFoundError("配置不存在")
    if not cfg.enabled:
        raise BadRequestError("该配置已禁用，请先启用再设为默认")
    rows = await db.execute(
        select(LLMConfig).where(LLMConfig.is_default.is_(True), LLMConfig.id != cfg_id)
    )
    for other in rows.scalars().all():
        other.is_default = False
    cfg.is_default = True
    await db.commit()
    return {"code": 200, "message": f"已切换到 {cfg.name}", "data": _to_llm_out(cfg)}


@router.post("/llm-configs")
async def create_llm_config(
    data: LLMConfigCreateIn,
    _: User = Depends(get_current_user_dep),
    db: AsyncSession = Depends(get_db),
):
    """新增大模型配置。设为默认时会取消其他默认项。"""
    if not data.api_key.strip():
        raise BadRequestError("API Key 不能为空")
    if data.is_default:
        rows = await db.execute(select(LLMConfig).where(LLMConfig.is_default.is_(True)))
        for c in rows.scalars().all():
            c.is_default = False

    payload = data.model_dump()
    payload["base_url"] = _validated_remote_base(data.base_url)
    payload["api_key"] = data.api_key.strip()
    payload["user_agent"] = _clean_user_agent(data.user_agent)
    cfg = LLMConfig(**payload)
    db.add(cfg)
    await db.flush()
    await db.refresh(cfg)
    return {"code": 200, "message": "已创建", "data": _to_llm_out(cfg)}


@router.put("/llm-configs/{cfg_id}")
async def update_llm_config(
    cfg_id: int,
    data: LLMConfigUpdateIn,
    _: User = Depends(get_current_user_dep),
    db: AsyncSession = Depends(get_db),
):
    """更新大模型配置。api_key 传空则保留原值。"""
    cfg = await db.get(LLMConfig, cfg_id)
    if not cfg:
        raise NotFoundError("配置不存在")

    if data.is_default:
        rows = await db.execute(
            select(LLMConfig).where(LLMConfig.is_default.is_(True), LLMConfig.id != cfg_id)
        )
        for c in rows.scalars().all():
            c.is_default = False

    payload = data.model_dump()
    payload["base_url"] = _validated_remote_base(data.base_url)
    payload["user_agent"] = _clean_user_agent(data.user_agent)
    if not payload.get("api_key"):
        payload.pop("api_key", None)  # 不覆盖已存的 key
    else:
        payload["api_key"] = payload["api_key"].strip()
    for k, v in payload.items():
        setattr(cfg, k, v)
    await db.flush()
    await db.refresh(cfg)
    return {"code": 200, "message": "已更新", "data": _to_llm_out(cfg)}


@router.post("/llm-configs/discover-models")
async def discover_llm_models(
    data: LLMRemoteProbeIn,
    _: User = Depends(get_current_user_dep),
    db: AsyncSession = Depends(get_db),
):
    """使用配置中的 API 凭据读取远端 OpenAI/Anthropic 兼容模型列表。"""
    base_url, api_key, provider, user_agent = await _remote_probe_values(data, db)
    headers = _remote_probe_headers(provider, api_key, user_agent)
    if _PRESETS_BY_VALUE.get(provider, {}).get("protocol") == "anthropic":
        model_urls = [
            f"{base_url}/models",
            f"{base_url}/v1/models" if not base_url.endswith("/v1") else "",
        ]
    else:
        model_urls = [
            f"{base_url}/models",
            f"{base_url}/v1/models" if not base_url.endswith("/v1") else "",
        ]
    endpoint, payload = await _get_first_remote_json(model_urls, headers)
    models = _extract_remote_models(payload)
    if not models:
        raise BadRequestError("远端接口返回了空的模型列表")
    return {
        "code": 200,
        "message": "模型列表获取成功",
        "data": {"models": models, "endpoint": endpoint},
    }


@router.post("/llm-configs/query-usage")
async def query_llm_usage(
    data: LLMRemoteProbeIn,
    _: User = Depends(get_current_user_dep),
    db: AsyncSession = Depends(get_db),
):
    """查询供应商公开的 Key 用量接口；供应商不支持时返回明确错误。"""
    if data.config_id:
        cfg = await db.get(LLMConfig, data.config_id)
        if not cfg:
            raise NotFoundError("配置不存在")
        if not cfg.usage_query_enabled and not data.usage_query_enabled:
            raise BadRequestError("该配置已关闭用量查询")
    elif not data.usage_query_enabled:
        raise BadRequestError("请先开启用量查询")

    base_url, api_key, provider, user_agent = await _remote_probe_values(data, db)
    endpoint, payload = await _get_first_remote_json(
        _usage_urls(base_url, provider),
        _remote_probe_headers(provider, api_key, user_agent),
    )
    return {
        "code": 200,
        "message": "用量查询成功",
        "data": {
            "endpoint": endpoint,
            "summary": _usage_summary(payload),
            "raw": payload,
        },
    }


@router.delete("/llm-configs/{cfg_id}")
async def delete_llm_config(
    cfg_id: int,
    _: User = Depends(get_current_user_dep),
    db: AsyncSession = Depends(get_db),
):
    """删除大模型配置。"""
    cfg = await db.get(LLMConfig, cfg_id)
    if not cfg:
        raise NotFoundError("配置不存在")
    await db.delete(cfg)
    return {"code": 200, "message": "已删除", "data": {"id": cfg_id}}


# ==================== 会话 ====================
async def _stale_generation_reason(
    db: AsyncSession, session: ChatSession, elapsed: timedelta
) -> str:
    """给残留的 processing 会话写一段**只有事实**的说明。

    旧文案列了三条硬编码猜测（连接超时/流中断/进程重启），三条都可能不是真因，
    读的人拿不到任何可操作信息。这里只陈述能查到的：等了多久、绑的哪个模型配置、
    有没有落下助手回复。真正的失败原因由 _stream_response 写进 generation_error，
    走到看门狗说明连那一步都没跑到——通常就是进程被硬杀。
    """
    minutes = int(elapsed.total_seconds() // 60)
    facts = [f"该会话在「处理中」状态停留了约 {minutes} 分钟，期间未记录任何终态"]

    if session.llm_config_id:
        cfg = await db.get(LLMConfig, session.llm_config_id)
        if cfg is not None:
            facts.append(f"绑定模型配置：{cfg.name}（{cfg.provider} / {cfg.model}）")
        else:
            facts.append(f"绑定的模型配置 id={session.llm_config_id} 已被删除")
    else:
        facts.append("未绑定固定模型配置，走的是默认配置 + 故障转移")

    last = await db.scalar(
        select(ChatMessage)
        .where(ChatMessage.session_id == session.id)
        .order_by(ChatMessage.id.desc())
        .limit(1)
    )
    if last is not None and last.role == "assistant":
        facts.append(f"最后一条消息是助手回复（{len(last.content or '')} 字），内容已保留")
    else:
        facts.append("没有落下任何助手回复，模型输出未能保存")

    facts.append(
        "正常的中断/失败现在都会即时写明原因；走到这条说明后端进程在生成期间被强制结束。"
        "状态已解除，可直接重发"
    )
    return " | ".join(facts)


@router.get("/sessions")
async def list_sessions(
    current: User = Depends(get_current_user_dep), db: AsyncSession = Depends(get_db)
):
    """当前用户的会话列表（含消息数）。"""
    result = await db.execute(
        select(ChatSession)
        .where(ChatSession.user_id == current.id)
        .order_by(ChatSession.id.desc())
    )
    sessions = result.scalars().all()
    out = []
    repaired_stale = False
    for s in sessions:
        cnt = await db.scalar(
            select(func.count(ChatMessage.id)).where(ChatMessage.session_id == s.id)
        )
        generation_status = s.generation_status or "idle"
        generation_error = s.generation_error
        if generation_status == "processing" and s.generation_started_at:
            started_at = s.generation_started_at
            if started_at.tzinfo is None:
                started_at = started_at.replace(tzinfo=timezone.utc)
            elapsed = datetime.now(timezone.utc) - started_at
            # 阈值取 10 分钟而非 2 分钟：正常中断/失败/客户端断连现在都会由
            # _stream_response 与启动清扫立即写终态，看门狗只用来兜"进程被硬杀、
            # 连 lifespan 收尾都没跑"这一种残留。阈值太短会把长回答误判成失败
            # （流式的 read 超时是块间空闲 60s，不限制整段生成时长）。
            if elapsed > timedelta(minutes=10):
                generation_status = "failed"
                generation_error = await _stale_generation_reason(db, s, elapsed)
                s.generation_status = generation_status
                s.generation_error = generation_error
                repaired_stale = True
        out.append(
            {
                "id": s.id,
                "title": s.title,
                "llm_config_id": s.llm_config_id,
                "message_count": cnt or 0,
                "created_at": s.created_at.isoformat() if s.created_at else None,
                "generation_status": generation_status,
                "generation_error": generation_error,
                "generation_started_at": (
                    s.generation_started_at.isoformat()
                    if s.generation_started_at
                    else None
                ),
            }
        )
    if repaired_stale:
        await db.commit()
    return {"code": 200, "message": "success", "data": out}


class SessionIn(BaseModel):
    title: str = "新对话"
    llm_config_id: int | None = None


@router.post("/sessions")
async def create_session(
    data: SessionIn,
    current: User = Depends(get_current_user_dep),
    db: AsyncSession = Depends(get_db),
):
    """新建会话。"""
    s = ChatSession(title=data.title, user_id=current.id, llm_config_id=data.llm_config_id)
    db.add(s)
    await db.flush()
    await db.refresh(s)
    return {
        "code": 200,
        "message": "已创建",
        "data": {
            "id": s.id,
            "title": s.title,
            "message_count": 0,
            "generation_status": "idle",
            "generation_error": None,
            "generation_started_at": None,
        },
    }


@router.delete("/sessions/{session_id}")
async def delete_session(
    session_id: int,
    _: User = Depends(get_current_user_dep),
    db: AsyncSession = Depends(get_db),
):
    """删除会话（级联删除消息，但产物解耦保留：置空 session_id）。"""
    s = await db.get(ChatSession, session_id)
    if not s:
        raise NotFoundError("会话不存在")
    # 产物归 Skills，不随会话删除：把产物上的 session_id 置空，
    # 即使外键 SET NULL 未生效（如 SQLite 未开 FK）也保证产物留存。
    await db.execute(
        sa_update(SkillArtifact.__table__)
        .where(SkillArtifact.__table__.c.session_id == session_id)
        .values(session_id=None)
    )
    await db.delete(s)
    return {"code": 200, "message": "已删除", "data": {"id": session_id}}


@router.post("/sessions/{session_id}/reset-generation")
async def reset_generation(
    session_id: int,
    _: User = Depends(get_current_user_dep),
    db: AsyncSession = Depends(get_db),
):
    """手动解除会话的「处理中」状态（前端「终止并重置」按钮）。

    存在的意义：即使后端把终态写漏了（进程被硬杀、极端竞态），用户也不必等看门狗
    到点，一键就能继续用这个会话。已生成的消息一律不动，只改状态位。
    """
    s = await db.get(ChatSession, session_id)
    if not s:
        raise NotFoundError("会话不存在")
    previous = s.generation_status or "idle"
    if previous != "processing":
        # 已是终态：仅清空状态位，返回原状态供前端提示
        _set_generation_state(s, "idle", None)
        await db.commit()
        return {
            "code": 200,
            "message": "该会话本就不在处理中，已重置",
            "data": {"id": session_id, "previous_status": previous},
        }

    elapsed = timedelta(0)
    if s.generation_started_at:
        started_at = s.generation_started_at
        if started_at.tzinfo is None:
            started_at = started_at.replace(tzinfo=timezone.utc)
        elapsed = datetime.now(timezone.utc) - started_at
    reason = await _stale_generation_reason(db, s, elapsed)
    _set_generation_state(s, "aborted", f"用户手动终止 | {reason}")
    await db.commit()
    return {
        "code": 200,
        "message": "已终止并重置",
        "data": {
            "id": session_id,
            "previous_status": previous,
            "elapsed_seconds": round(elapsed.total_seconds()),
            "generation_error": s.generation_error,
        },
    }


@router.get("/sessions/{session_id}/messages")
async def list_messages(
    session_id: int,
    _: User = Depends(get_current_user_dep),
    db: AsyncSession = Depends(get_db),
):
    """会话消息列表。"""
    result = await db.execute(
        select(ChatMessage)
        .where(ChatMessage.session_id == session_id)
        .order_by(ChatMessage.id)
    )
    out = []
    for m in result.scalars().all():
        # 模型字段为 meta（JSON: {"files":[],"kb":[],"skills":[]}）。
        # 同时回 meta（完整）与 attachments（仅 files 的 name，兼容旧前端类型）。
        meta_obj = json.loads(m.meta) if m.meta else None
        out.append(
            {
                "id": m.id,
                "role": m.role,
                "content": m.content,
                "attachments": (
                    [f.get("name") for f in (meta_obj.get("files") or [])]
                    if meta_obj
                    else []
                ),
                "meta": meta_obj,
                "created_at": m.created_at.isoformat() if m.created_at else None,
            }
        )
    return {"code": 200, "message": "success", "data": out}


# ==================== 对话 ====================
class UploadedFileRef(BaseModel):
    """对话引用的文件附件元信息（文件本身已通过 /ai/upload 上传落盘）。"""
    name: str
    url: str  # 相对站点路径，如 /uploads/ai/xxx.bin
    content_type: str | None = None
    size: int = 0


class ChatIn(BaseModel):
    session_id: int | None = None
    content: str
    llm_config_id: int | None = None
    ref_skills: list[str] = []
    ref_kbs: list[int] = []
    files: list[UploadedFileRef] = []  # AI-02：引用已上传的图片/文件
    top_k: int = 5  # 每个引用知识库的检索条数
    stream: bool = False  # True 返回 SSE 流式


@router.post("/upload")
async def upload_chat_file(
    file: UploadFile,
    current: User = Depends(get_current_user_dep),
):
    """AI 对话上传图片/文件（最大 MAX_UPLOAD_SIZE_MB MB，默认 100MB）。

    落盘到 {UPLOAD_DIR}/ai/{uuid前缀}，返回相对 URL 供后续 chat 消息引用。
    大文件分块读取以校验大小，避免一次性 read 占内存。
    """
    max_bytes = settings.MAX_UPLOAD_SIZE_MB * 1024 * 1024
    save_dir = os.path.join(settings.UPLOAD_DIR, "ai")
    os.makedirs(save_dir, exist_ok=True)

    # 生成稳定文件名，保留原始扩展名便于内容类型推断与下载。
    # 扩展名同样先过一遍消毒：Windows 上 ".tx:t" 这种会被当成 NTFS 备用数据流写入。
    ext = os.path.splitext(safe_filename(file.filename, fallback="upload"))[1]
    safe_name = f"{uuid.uuid4().hex}{ext}"
    save_path = safe_join(save_dir, safe_name)

    written = 0
    try:
        with open(save_path, "wb") as f:
            while True:
                chunk = await file.read(1024 * 1024)  # 1MB 块
                if not chunk:
                    break
                written += len(chunk)
                if written > max_bytes:
                    f.close()
                    try:
                        os.remove(save_path)
                    except OSError:
                        pass
                    raise BadRequestError(
                        f"文件超过限制（最大 {settings.MAX_UPLOAD_SIZE_MB}MB）"
                    )
                f.write(chunk)
    except BadRequestError:
        raise
    except Exception as exc:  # noqa: BLE001
        try:
            os.remove(save_path)
        except OSError:
            pass
        raise BadRequestError(f"上传失败：{exc}")

    # 相对站点 URL（main.py 已把 UPLOAD_DIR 挂载到 /uploads）
    rel_url = f"{settings.UPLOAD_PUBLIC_PREFIX.rstrip('/')}/ai/{safe_name}"
    return {
        "code": 200,
        "message": "success",
        "data": {
            "name": file.filename or safe_name,
            "url": rel_url,
            "content_type": file.content_type,
            "size": written,
        },
    }


def _openai_headers(cfg: LLMConfig) -> dict:
    """OpenAI 兼容协议请求头。无 key 的本地推理（Ollama 等）不带 Authorization。"""
    headers = {
        "Content-Type": "application/json",
        "User-Agent": cfg.user_agent or "Prism/1.0",
    }
    if cfg.api_key:
        headers["Authorization"] = f"Bearer {cfg.api_key}"
    return headers


def _fallback_text(messages: list[dict], attempted: bool = False) -> str:
    """降级文案。

    两种降级成因必须分开说，否则正文会撒谎：
    - attempted=False：确实没有可用候选（没配 key / 全停用）→ 让用户去加 Key。
    - attempted=True：候选都试过了但一个都没连上（地址不通 / 401 / 502 / 超时）→
      Key 明明配了，还说"未配置 API Key"就是误诊，用户会照着错的方向排查。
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
    if _requires_key(cfg) and not cfg.api_key:
        return False
    return True


async def _failover_candidates(
    db: AsyncSession, primary: LLMConfig | None
) -> list[LLMConfig]:
    """故障转移候选集（§3.1 新能力）。

    顺序：primary（请求指定/会话绑定/默认）起头，其余 enabled 且可用的 LLMConfig
    按用户设定的 priority 升序追加（同优先级下默认项优先、再按 id 升序），去重。
    primary 自身不可用（如需 key 但未配）则不计入，避免把不可用者排第一白白浪费一轮。
    至少返回一条（即便只有 primary 可用，或全部不可用时返回空列表交由降级文案兜底）。
    """
    # 其余 enabled 配置按用户排定的优先级升序；priority 相同再退回原有的 is_default/id 规则
    rows = await db.execute(
        select(LLMConfig)
        .where(LLMConfig.enabled.is_(True))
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
    db: AsyncSession, primary: LLMConfig | None, messages: list[dict]
) -> tuple[str, LLMConfig | None]:
    """非流式调用带故障转移（§3.1 新能力）。

    逐候选调用，超时/失败自动切下一个；全部失败才回本地降级。
    返回 (reply, used_cfg)；used_cfg 为 None 表示走了降级文案。
    """
    candidates = await _failover_candidates(db, primary)
    failures: list[str] = []

    for cfg in candidates:
        try:
            reply = await _call_llm(cfg, messages)
        except Exception as exc:  # noqa: BLE001
            # _call_llm 内部已 try 包裹，这里的异常极罕见（如 DB 层），仍按失败转移
            failures.append(f"{cfg.name}({cfg.provider}): {type(exc).__name__}")
            continue
        # _call_llm 对「需 key 未配」「调用异常」返回的是降级/失败文案，
        # 用前缀区分：失败文案说明这次调用没真正成功，应继续转移。
        if reply.startswith("【模型调用失败】") or reply.startswith("【本地降级模式】"):
            failures.append(f"{cfg.name}({cfg.provider}): {reply}")
            continue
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


# 显式分段超时，取代此前的 timeout=60 / timeout=120 单值：
# - connect 短：地址写错/网关不通 10 秒就暴露，而不是让用户干等两分钟；
# - read 是"两次收包之间"的空闲上限，流式下天然就是块间空闲看门狗，
#   不限制整段生成时长，长回答不会被腰斩。
_LLM_TIMEOUT = httpx.Timeout(connect=10.0, read=60.0, write=30.0, pool=5.0)


async def _call_llm(
    cfg: LLMConfig, messages: list[dict]
) -> str:
    """调用 LLM（非流式）。按预设的 protocol 分流：

    - protocol=openai：走 `/chat/completions`（OpenAI / DeepSeek / 通义 / Kimi / GLM /
      豆包 / 硅基流动 / OpenRouter / Ollama / 任意兼容网关，均共用这一分支）。
    - protocol=anthropic：走 Anthropic Messages API `/v1/messages`
      （system 单独传，max_tokens 必填）。

    需要 key 的供应商未配置 api_key 时返回本地降级回复，保证功能可用不报错。
    """
    if not cfg or (_requires_key(cfg) and not cfg.api_key):
        return _fallback_text(messages)

    protocol = _preset(cfg).get("protocol", "openai")

    try:
        if protocol == "anthropic":
            # Anthropic Messages API：把 OpenAI 风格的 system message 抽出来单独传
            system_parts = [m["content"] for m in messages if m.get("role") == "system"]
            user_msgs = [m for m in messages if m.get("role") in ("user", "assistant")]
            base = _resolve_base_url(cfg, "https://api.anthropic.com")
            url = f"{base}/v1/messages"
            headers = {
                "x-api-key": cfg.api_key,
                "anthropic-version": "2023-06-01",
                "Content-Type": "application/json",
                "User-Agent": cfg.user_agent or "Prism/1.0",
            }
            body = {
                "model": cfg.model,
                "max_tokens": 2048,
                "system": "\n\n".join(system_parts) if system_parts else None,
                "messages": [
                    {"role": m["role"], "content": m["content"]} for m in user_msgs
                ],
            }
            # system 为空时不传该字段
            if not body["system"]:
                body.pop("system")
            async with httpx.AsyncClient(timeout=_LLM_TIMEOUT) as client:
                resp = await client.post(url, headers=headers, json=body)
                resp.raise_for_status()
                data = resp.json()
                # Anthropic 返回 {"content": [{"type":"text","text": "..."}]}
                return "".join(
                    blk.get("text", "")
                    for blk in data.get("content", [])
                    if blk.get("type") == "text"
                )
        else:
            # OpenAI 兼容协议
            base = _resolve_base_url(cfg, "https://api.openai.com/v1")
            url = f"{base}/chat/completions"
            body = {"model": cfg.model, "messages": messages, "stream": False}
            async with httpx.AsyncClient(timeout=_LLM_TIMEOUT) as client:
                resp = await client.post(url, headers=_openai_headers(cfg), json=body)
                resp.raise_for_status()
                data = resp.json()
                return data["choices"][0]["message"]["content"]
    except Exception as exc:  # noqa: BLE001
        return f"【模型调用失败】{type(exc).__name__}: {exc}"


async def _call_llm_stream(cfg: LLMConfig, messages: list[dict]):
    """流式调用 LLM，逐 token yield 文本片段（非阻塞）。

    - protocol=openai：SSE `stream:true`，每行 `data: {..}`，
      取 `choices[0].delta.content`；末尾 `data: [DONE]`。
    - protocol=anthropic：Anthropic `stream:true`，事件 `content_block_delta`
      取 `delta.text`，`message_stop` 收尾。
    - 需要 key 但未配：走降级文案，按标点切片模拟流式，保证前端流式体验一致。

    yield 出去的每个 chunk 是纯文本增量；调用方负责 SSE 包装。
    """
    if not cfg or (_requires_key(cfg) and not cfg.api_key):
        for piece in _split_for_stream(_fallback_text(messages)):
            yield piece
        return

    protocol = _preset(cfg).get("protocol", "openai")

    try:
        if protocol == "anthropic":
            system_parts = [m["content"] for m in messages if m.get("role") == "system"]
            user_msgs = [m for m in messages if m.get("role") in ("user", "assistant")]
            base = _resolve_base_url(cfg, "https://api.anthropic.com")
            url = f"{base}/v1/messages"
            headers = {
                "x-api-key": cfg.api_key,
                "anthropic-version": "2023-06-01",
                "Content-Type": "application/json",
                "User-Agent": cfg.user_agent or "Prism/1.0",
            }
            body = {
                "model": cfg.model,
                "max_tokens": 2048,
                "stream": True,
                "system": "\n\n".join(system_parts) if system_parts else None,
                "messages": [
                    {"role": m["role"], "content": m["content"]} for m in user_msgs
                ],
            }
            if not body["system"]:
                body.pop("system")
            async with httpx.AsyncClient(timeout=_LLM_TIMEOUT) as client:
                async with client.stream("POST", url, headers=headers, json=body) as resp:
                    resp.raise_for_status()
                    async for line in resp.aiter_lines():
                        if not line or not line.startswith("data:"):
                            continue
                        data = line[len("data:"):].strip()
                        if data == "[DONE]":
                            return
                        try:
                            evt = json.loads(data)
                        except Exception:  # noqa: BLE001
                            continue
                        if evt.get("type") == "content_block_delta":
                            delta = evt.get("delta", {})
                            if delta.get("type") == "text_delta":
                                yield delta.get("text", "")
        else:
            base = _resolve_base_url(cfg, "https://api.openai.com/v1")
            url = f"{base}/chat/completions"
            body = {"model": cfg.model, "messages": messages, "stream": True}
            async with httpx.AsyncClient(timeout=_LLM_TIMEOUT) as client:
                async with client.stream(
                    "POST", url, headers=_openai_headers(cfg), json=body
                ) as resp:
                    resp.raise_for_status()
                    async for line in resp.aiter_lines():
                        if not line or not line.startswith("data:"):
                            continue
                        data = line[len("data:"):].strip()
                        if data == "[DONE]":
                            return
                        try:
                            evt = json.loads(data)
                        except Exception:  # noqa: BLE001
                            continue
                        choices = evt.get("choices") or []
                        if choices:
                            delta = choices[0].get("delta", {})
                            piece = delta.get("content")
                            if piece:
                                yield piece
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
):
    """流式调用带故障转移（§3.1 新能力）。

    策略：逐候选先尝试取首个有效 chunk（连接阶段），连接成功（拿到正常首块）后锁定该候选，
    把首块及剩余 chunks 全部向下游 yield；若首块是失败/降级标记（说明该候选没真正起来），
    切下一个候选；全部失败才流式下发本地降级文案。

    一旦首个正常 chunk 已 yield，该候选后续若中段异常无法再转移（已向客户端输出），
    只能 yield 失败尾注。这与非流式一致：故障转移只在「尚未向客户端输出有效内容前」成立。

    ``diag`` 传入时逐候选登记尝试结果（name/provider/ok/error），并在锁定候选后置
    ``diag["succeeded"]``。调用方据此把"到底是谁挂了、怎么挂的"写进 generation_error，
    而不必去解析正文里的降级文案。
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
        it = _call_llm_stream(cfg, messages)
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
        return  # 选中候选即结束，不继续下一个

    # 全部候选失败 → 流式下发降级文案
    # attempted 取决于到底有没有真试过：试过了还说"没配 Key"会把用户引到错的排查方向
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


# ==================== Skills 正文注入 + 产物自动落库 ====================
_ARTIFACT_TAG = "PRISM-ARTIFACT"  # 模型产出产物用的围栏标记头


async def _skill_runtime_context(db: AsyncSession, skill_names: list[str]) -> dict[str, str]:
    """按技能名查 Skill 表，读 install_path 下的 SKILL.md（回退 description）。

    返回 {name: 正文}；读不到的技能只记名。同时把可生成产物的引导拼在 system_prompt 里。
    """
    ctx: dict[str, str] = {}
    if not skill_names:
        return ctx
    rows = await db.execute(select(Skill).where(Skill.name.in_(skill_names)))
    for s in rows.scalars().all():
        body = _read_skill_body(s)
        if body:
            ctx[s.name] = body
    return ctx


def _read_skill_body(skill: Skill) -> str:
    """Read a root or nested skill manifest, falling back to the description."""
    if skill.install_path:
        root = Path(skill.install_path)
        candidates = [
            root / "SKILL.md",
            root / "skill.md",
            root / "skills" / skill.name / "SKILL.md",
            root / ".agents" / "skills" / skill.name / "SKILL.md",
            root / ".cursor" / "skills" / skill.name / "SKILL.md",
        ]
        candidates.extend(root.glob("skills/*/SKILL.md"))
        candidates.extend(root.glob(".agents/skills/*/SKILL.md"))
        # 顶层一目录一技能的仓库布局（github.com/liyeshunag/skills 就是这种）。
        # 新导入的记录 install_path 已直接指到技能目录，上面第一条就能命中；
        # 这两行是给历史记录兜底——它们的 install_path 还指着仓库根，
        # 少了这层 glob 就只能退到 README.md，把仓库说明当成技能正文喂给模型。
        candidates.extend(root.glob("*/SKILL.md"))
        candidates.extend(root.glob("*/skill.md"))
        candidates.append(root / "README.md")
        for path in candidates:
            if path.is_file():
                try:
                    return path.read_text(encoding="utf-8")
                except OSError:
                    continue
    return (skill.description or "").strip()


SKILL_ARTIFACT_INSTRUCTION = (
    "你可以按要求产出 Skills 运行产物（如生成的测试脚本/配置/数据集等）。"
    "当需要把一个文件作为产物落库时，用如下围栏格式输出（可多个），"
    "中文+原文不要改动围栏内部：\n"
    f"```{_ARTIFACT_TAG}:<文件名>::<content-type>\n<文件内容>\n```\n"
    "示例：\n"
    f"```{_ARTIFACT_TAG}:test_demo.py::text/x-python\nimport pytest\n"
    "def test_ok(): assert True\n```\n"
    "围栏内的文件名不可含换行；content-type 可省略（默认纯文本）。"
)


def _extract_artifacts(reply: str) -> list[dict]:
    """从模型回复中解析 `<ARTIFACT_TAG>:filename::ctype\\n<body>\\n``` 产物块。

    返回 [{filename, content_type, content}]。解析用简单状态机，正则在多语言围栏里不稳。
    """
    out: list[dict] = []
    fence = f"```{_ARTIFACT_TAG}"
    i = 0
    while True:
        idx = reply.find(fence, i)
        if idx < 0:
            break
        # 头行：fence:filename::ctype
        line_end = reply.find("\n", idx)
        if line_end < 0:
            break
        header = reply[idx + len(fence):line_end].strip().strip(":")
        # end fence = 下一个 ``` (从 body 开始找)
        body_start = line_end + 1
        close = reply.find("```", body_start)
        if close < 0:
            break
        body = reply[body_start:close]
        if body.endswith("\n"):
            body = body[:-1]
        # 解析 filename::ctype
        if "::" in header:
            filename, ctype = header.split("::", 1)
        else:
            filename, ctype = header.strip(), ""
        filename = filename.strip()
        if filename:
            out.append(
                {
                    "filename": os.path.basename(filename),
                    "content_type": ctype.strip() or None,
                    "content": body,
                }
            )
        i = close + 3
    return out


async def _persist_artifacts(
    db: AsyncSession,
    artifacts: list[dict],
    *,
    skill_id: int | None,
    session_id: int | None,
    generation_duration_ms: int | None = None,
) -> int:
    """把产物落盘并写入 SkillArtifact 表。返回落库条数。"""
    if not artifacts:
        return 0
    art_dir = os.path.join(settings.UPLOAD_DIR, "artifacts")
    os.makedirs(art_dir, exist_ok=True)
    count = 0
    for a in artifacts:
        data = a["content"].encode("utf-8")
        # 文件名是模型生成的，同样不可信：先压成纯文件名（防 ../ 穿越），
        # 再加 8 位随机前缀防同名覆盖。展示名用压过的那个，和磁盘上的保持一致。
        import secrets

        display_name = safe_filename(a["filename"], fallback="artifact")
        path = safe_join(art_dir, f"art_{secrets.token_hex(4)}_{display_name}")
        with open(path, "wb") as f:
            f.write(data)
        from app.models.ai import SkillArtifact as _SA

        db.add(
            _SA(
                skill_id=skill_id,
                session_id=session_id,
                filename=display_name,
                file_path=path,
                size_bytes=len(data),
                content_type=a["content_type"],
                generation_duration_ms=generation_duration_ms,
            )
        )
        count += 1
    if count:
        await db.flush()
    return count


def _strip_artifact_blocks(reply: str) -> str:
    """把回复中的产物围栏块替换成简短「产物已落库」提示行，避免重复展示内容。"""
    fence = f"```{_ARTIFACT_TAG}"
    out = reply
    # 反复移除首个匹配块
    while True:
        idx = out.find(fence)
        if idx < 0:
            break
        line_end = out.find("\n", idx)
        if line_end < 0:
            break
        close = out.find("```", line_end + 1)
        if close < 0:
            break
        header = out[idx + len(fence):line_end].strip().strip(":")
        fname = header.split("::", 1)[0].strip() if "::" in header else header.strip()
        placeholder = f"📦 产物已落库：{fname}" if fname else "📦 产物已落库"
        # 去 close 后的换行
        end = close + 3
        if end < len(out) and out[end] == "\n":
            end += 1
        out = out[:idx] + placeholder + out[end:]
    return out


@router.post("/chat")
async def chat(
    payload: ChatIn,
    current: User = Depends(get_current_user_dep),
    db: AsyncSession = Depends(get_db),
):
    """发送消息并获取 AI 回复（非流式）。"""
    # 1) 确定会话（无则自动创建，标题取首句）
    if payload.session_id:
        session = await db.get(ChatSession, payload.session_id)
        if not session:
            raise NotFoundError("会话不存在")
        if payload.llm_config_id is not None:
            session.llm_config_id = payload.llm_config_id
    else:
        title = payload.content[:20] or "新对话"
        session = ChatSession(
            title=title, user_id=current.id, llm_config_id=payload.llm_config_id
        )
        db.add(session)
        await db.flush()
        await db.refresh(session)

    # 2) 存用户消息（含附件/引用来源 meta）
    meta = {
        "files": [f.model_dump() for f in payload.files],
        "kb": payload.ref_kbs,
        "skills": payload.ref_skills,
    }
    user_msg = ChatMessage(
        session_id=session.id,
        role="user",
        content=payload.content,
        meta=json.dumps(meta, ensure_ascii=False) if any(meta.values()) else None,
    )
    db.add(user_msg)
    await db.flush()
    _set_generation_state(session, "processing")
    await db.commit()

    # 3) 取模型配置（优先请求指定 → 会话绑定 → 默认）
    cfg = None
    cfg_id = payload.llm_config_id or session.llm_config_id
    if cfg_id:
        cfg = await db.get(LLMConfig, cfg_id)
    if not cfg:
        cfg = await db.scalar(
            select(LLMConfig).where(
                LLMConfig.is_default.is_(True), LLMConfig.enabled.is_(True)
            )
        )
    if not cfg:
        cfg = await db.scalar(select(LLMConfig).where(LLMConfig.enabled.is_(True)))

    executable_skill = await find_executable_skill(db, payload.ref_skills, payload.content)
    if executable_skill:
        if payload.stream:
            return StreamingResponse(
                _stream_skill_response(
                    session_id=session.id,
                    skill_id=executable_skill.id,
                    content=payload.content,
                    cfg=cfg,
                ),
                media_type="text/event-stream",
                headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
            )
        try:
            chunks: list[str] = []
            async for line in execute_skill(db, executable_skill.id, payload.content, session.id):
                chunks.append(line)
            reply = "\n".join(chunks)
            ai_msg = ChatMessage(session_id=session.id, role="assistant", content=reply)
            db.add(ai_msg)
            _set_generation_state(session, "completed")
            await db.commit()
            await db.refresh(ai_msg)
        except asyncio.CancelledError:
            finalize_generation_detached(
                session.id, "aborted", "技能执行被中断：客户端在返回前断开了连接"
            )
            raise
        except Exception as exc:  # noqa: BLE001
            await db.rollback()
            await _mark_generation_state(
                db, session.id, "failed", f"{type(exc).__name__}: {exc}"
            )
            raise
        return {
            "code": 200,
            "message": "success",
            "data": {
                "session_id": session.id,
                "session_title": session.title,
                "reply": reply,
                "message_id": ai_msg.id,
                "model": cfg.model if cfg else None,
                "provider": cfg.provider if cfg else None,
            },
        }

    # 4) 组装历史上下文（最近 20 条）
    rows = await db.execute(
        select(ChatMessage)
        .where(ChatMessage.session_id == session.id)
        .order_by(ChatMessage.id.desc())
        .limit(20)
    )
    history = list(reversed(rows.scalars().all()))

    system_prompt = "你是自动化测试平台的 AI 助手，擅长接口测试、UI 自动化、性能测试与测试用例设计。"
    if payload.ref_skills:
        skill_context = await _skill_runtime_context(db, payload.ref_skills)
        system_prompt += f"\n已引用技能：{', '.join(payload.ref_skills)}"
        for name, body in skill_context.items():
            system_prompt += f"\n\n【技能 {name} 正文】\n{body}"
        if skill_context:
            system_prompt += f"\n\n{SKILL_ARTIFACT_INSTRUCTION}"

    # AI-02：告知模型用户上传的文件附件清单（文件已落盘，模型可凭名称/类型理解意图；
    #        真多模态需 provider 视觉接口，此处先把"文件可见"打通，留言文字内容由模型解读）。
    if payload.files:
        file_lines = [
            f"- {f.name}（{f.content_type or '未知类型'}，{f.size} 字节，{f.url}）"
            for f in payload.files
        ]
        system_prompt += "\n用户随消息上传了以下文件附件，请理解并据此作答：\n" + "\n".join(file_lines)

    # RAG：真检索引用知识库命中片段，注入 system_prompt 作为上下文（AI-04）
    if payload.ref_kbs:
        rag_parts: list[str] = []
        for kb_id in payload.ref_kbs:
            try:
                hits = await search_kb(db, kb_id, payload.content, top_k=payload.top_k)
                ctx = build_rag_context(hits)
                if ctx:
                    rag_parts.append(f"【知识库 #{kb_id}】\n{ctx}")
            except Exception as exc:  # noqa: BLE001
                # 单库检索失败不阻断对话
                rag_parts.append(f"【知识库 #{kb_id} 检索失败】：{exc}")
        if rag_parts:
            system_prompt += "\n\n以下为引用知识库的检索上下文，请据此作答：\n" + "\n\n".join(
                rag_parts
            )
        else:
            system_prompt += "\n已引用知识库但未检索到相关内容。"

    messages = [{"role": "system", "content": system_prompt}]
    messages += [{"role": m.role, "content": m.content} for m in history]

    # 5) 调用模型（流式 or 非流式）——跨供应商自动故障转移（§3.1 新能力）
    if payload.stream:
        return StreamingResponse(
            _stream_response(
                messages, cfg, session_id=session.id
            ),
            media_type="text/event-stream",
            headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
        )

    generation_started = time.perf_counter()
    try:
        reply, used_cfg = await _call_llm_failover(db, cfg, messages)
        generation_duration_ms = round((time.perf_counter() - generation_started) * 1000)
        artifacts = _extract_artifacts(reply)
        if artifacts:
            await _persist_artifacts(
                db,
                artifacts,
                skill_id=None,
                session_id=session.id,
                generation_duration_ms=generation_duration_ms,
            )
            reply = _strip_artifact_blocks(reply)

        # 6) 存 AI 回复
        ai_msg = ChatMessage(session_id=session.id, role="assistant", content=reply)
        db.add(ai_msg)
        _set_generation_state(session, "completed")
        await db.commit()
        await db.refresh(ai_msg)
    except asyncio.CancelledError:
        # 非流式也会被客户端断连取消（CancelledError 继承 BaseException，
        # 下面的 except Exception 抓不到），同样只能派独立任务落终态。
        finalize_generation_detached(
            session.id, "aborted", "生成被中断：客户端在模型返回前断开了连接"
        )
        raise
    except Exception as exc:  # noqa: BLE001
        await db.rollback()
        await _mark_generation_state(
            db, session.id, "failed", f"{type(exc).__name__}: {exc}"
        )
        raise

    return {
        "code": 200,
        "message": "success",
        "data": {
            "session_id": session.id,
            "session_title": session.title,
            "reply": reply,
            "message_id": ai_msg.id,
            "model": (used_cfg or cfg).model if (used_cfg or cfg) else None,
            "provider": (used_cfg or cfg).provider if (used_cfg or cfg) else None,
        },
    }


async def _stream_response(
    messages: list[dict], cfg: LLMConfig | None, session_id: int
):
    """SSE 流式包装：先发 session 头，逐 token 转发，结束后落库完整 reply。

    用独立 db session 贯穿流式（请求 session 在 StreamingResponse 发送时已结束）：
    该 session 既用于查故障转移候选集，也在末尾复用落库。
    SSE 数据格式：``data: {"txt": "..."}\\n\\n``，结束发 ``data: [DONE]``。

    终态落库的铁律：**每条退出路径都必须写终态**，否则会话永久 processing。
    中断路径（CancelledError / GeneratorExit）不能在本任务里 await 写库，
    统一走 ``finalize_generation_detached``；``finally`` 兜底补写漏网路径。
    """
    from app.database import async_session_maker

    collected: list[str] = []
    used_model = cfg.model if cfg else None
    # 逐候选诊断：谁试过、成没成、错在哪。故障转移全挂时写进 generation_error。
    diag: dict = {}
    terminal_written = False

    # 先发会话上下文，前端可立即绑定消息归属（model 先用 primary，转移后由 diag 帧回更）
    yield _sse({"session_id": session_id, "model": used_model})
    generation_started = time.perf_counter()

    # 独立 session 贯穿流式：故障转移候选查询 + 末尾落库复用
    async with async_session_maker() as db:
        try:
            async for piece in _call_llm_stream_failover(db, cfg, messages, diag):
                collected.append(piece)
                yield _sse({"txt": piece})
        except (asyncio.CancelledError, GeneratorExit):
            # 客户端断连（点停止/切页面/HMR 重载）或任务被取消。
            # GeneratorExit 是 BaseException 子类，`except Exception` 抓不到，必须显式列出。
            # 此处一个 await 都不能有，也不能再 yield（生成器已在关闭中）。
            finalize_generation_detached(
                session_id,
                "aborted",
                _generation_error_text(
                    "生成被中断：客户端断开连接或手动停止（模型侧未报错）", diag, collected
                ),
                "".join(collected) or None,
            )
            terminal_written = True
            raise
        except Exception as exc:  # noqa: BLE001
            await db.rollback()
            error = _generation_error_text(
                f"流式生成异常：{type(exc).__name__}: {exc}", diag, collected
            )
            await _mark_generation_state(db, session_id, "failed", error)
            terminal_written = True
            yield _sse({"error": error})
            yield "data: [DONE]\n\n"
            return

        # 先落库完整回复，再发结束标记。前端收到 [DONE] 后会立即刷新消息，
        # 若顺序相反会出现流式内容瞬间消失、列表暂时缺少最新回复。
        full = "".join(collected)
        # 所有候选都没连上：正文里是本地降级文案，状态必须记 failed 并带上逐候选原因，
        # 否则前端只看到一段"看着像回答"的文字，完全不知道模型根本没被调用到。
        all_failed = bool(diag.get("attempts")) and not diag.get("succeeded")
        try:
            visible_reply = full
            if full:
                generation_duration_ms = round(
                    (time.perf_counter() - generation_started) * 1000
                )
                artifacts = _extract_artifacts(full)
                if artifacts:
                    await _persist_artifacts(
                        db,
                        artifacts,
                        skill_id=None,
                        session_id=session_id,
                        generation_duration_ms=generation_duration_ms,
                    )
                    visible_reply = _strip_artifact_blocks(full)
                db.add(
                    ChatMessage(
                        session_id=session_id,
                        role="assistant",
                        content=visible_reply,
                    )
                )
            session = await db.get(ChatSession, session_id)
            if session is not None:
                if all_failed:
                    _set_generation_state(
                        session,
                        "failed",
                        _generation_error_text(
                            "所有已启用的模型配置都没连上，返回的是本地降级文案",
                            diag,
                            collected,
                        ),
                    )
                else:
                    _set_generation_state(session, "completed")
            await db.commit()
            terminal_written = True
        except Exception as exc:  # noqa: BLE001
            await db.rollback()
            error = f"回复保存失败：{type(exc).__name__}: {exc}"
            await _mark_generation_state(db, session_id, "failed", error)
            terminal_written = True
            yield _sse({"error": error})
        finally:
            # 兜底：上面每条路径都该写过终态；真漏了也绝不留 processing 给看门狗猜。
            if not terminal_written:
                finalize_generation_detached(
                    session_id, "failed", "生成提前结束且未记录终态（已由兜底补写）"
                )

        # 末尾补一帧诊断，前端可直接显示"实际用了哪个供应商 / 试了几个"
        yield _sse(
            {
                "diag": {
                    "succeeded": diag.get("succeeded"),
                    # 只有真连上了才报 model：全挂时回落到 used_model 会把"尝试过的模型名"
                    # 写成"回答你的模型"，正文其实是本地降级文案——又是一句好看的假话。
                    # succeeded 为空时置 None，消费方只能去看 attempts。
                    "model": diag.get("model") if diag.get("succeeded") else None,
                    "attempts": diag.get("attempts") or [],
                    "chars": len(full),
                    "duration_ms": round((time.perf_counter() - generation_started) * 1000),
                }
            }
        )
        yield "data: [DONE]\n\n"


async def _stream_skill_response(
    *, session_id: int, skill_id: int, content: str, cfg: LLMConfig | None
):
    """Run an executable skill through SSE and persist the visible summary."""
    from app.database import async_session_maker

    yield _sse({"session_id": session_id, "model": cfg.model if cfg else None})
    collected: list[str] = []
    terminal_written = False
    async with async_session_maker() as db:
        try:
            async for line in execute_skill(db, skill_id, content, session_id):
                piece = line + "\n"
                collected.append(piece)
                yield _sse({"txt": piece})
            full = "".join(collected).rstrip()
            if full:
                db.add(ChatMessage(session_id=session_id, role="assistant", content=full))
            session = await db.get(ChatSession, session_id)
            if session is not None:
                _set_generation_state(session, "completed")
            await db.commit()
            terminal_written = True
        except (asyncio.CancelledError, GeneratorExit):
            # 同 _stream_response：取消态里不能 await 写库，派独立任务落终态。
            finalize_generation_detached(
                session_id,
                "aborted",
                f"技能执行被中断：客户端断开或手动停止 | 已输出 {sum(len(p) for p in collected)} 字",
                "".join(collected).rstrip() or None,
            )
            terminal_written = True
            raise
        except Exception as exc:  # noqa: BLE001
            await db.rollback()
            message = f"技能执行失败：{type(exc).__name__}: {exc}"
            await _mark_generation_state(db, session_id, "failed", message)
            terminal_written = True
            yield _sse({"error": message})
        finally:
            if not terminal_written:
                finalize_generation_detached(
                    session_id, "failed", "技能执行提前结束且未记录终态（已由兜底补写）"
                )
        yield "data: [DONE]\n\n"


def _sse(obj: dict) -> str:
    """把 dict 包成一条 SSE data 帧。"""
    return f"data: {json.dumps(obj, ensure_ascii=False)}\n\n"
