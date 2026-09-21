"""AI 路由内部共享件（无路由）：生成状态机（processing/done/error 终态写入与站内通知）与上游 LLM 调用机制（failover、流式/非流式、超时与错误整形）。"""
import asyncio
import json
from datetime import datetime, timezone
import httpx
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from app.core.httpclient import trust_env_for
from app.models.ai import ChatMessage, ChatSession, LLMConfig
from app.models.notification import CATEGORY_AI_CHAT, LEVEL_FAILURE, LEVEL_SUCCESS
from app.services.inbox import push_notification
from app.services.llm_credentials import has_api_key, read_api_key
from app.services.llm_presets import preset_of as _preset, requires_key as _requires_key, resolve_base_url as _resolve_base_url

def _set_generation_state(
    session: ChatSession,
    status: str,
    error: str | None = None,
) -> None:
    session.generation_status = status
    session.generation_error = error[:2000] if error else None
    if status == "processing":
        session.generation_started_at = datetime.now(timezone.utc)


async def _notify_generation(
    session: ChatSession, status: str, error: str | None = None
) -> None:
    """把一次生成的终态送进站内收件箱（右上角铃铛）。

    只认 ``completed`` / ``failed``：``aborted`` 是用户自己按的停止、``idle`` 是手动
    解除卡死状态，都不是"刚发生了一件事"，通知了只会变噪音。启动清扫与列表看门狗
    同理不接——那是把陈旧 processing 抹平的运维动作，不是事件。

    成功走 ``merge``：同一会话反复对话时就地顶替旧条目，所以一个会话在铃铛里最多占
    一行；失败**每次独立成条**，因为每次的 error 都不同、都得单独点开看。

    `session.user_id` 为空（历史无主会话）时由 inbox 广播，不会静默丢掉。
    """
    if status == "completed":
        level = LEVEL_SUCCESS
        title = f"✅ AI 对话已完成：{session.title}"
        # completed 也可能带说明（技能跑了但缺模型解读收口），照实带上
        body = error or "回复已生成"
    elif status == "failed":
        level = LEVEL_FAILURE
        title = f"❌ AI 对话失败：{session.title}"
        body = error or "生成失败"
    else:
        return

    await push_notification(
        user_id=session.user_id,
        category=CATEGORY_AI_CHAT,
        level=level,
        title=title,
        body=body[:1000],
        source_id=session.id,
        merge=status == "completed",
    )


async def _mark_generation_state(
    db: AsyncSession, session_id: int, status: str, error: str | None = None
) -> None:
    session = await db.get(ChatSession, session_id)
    if session is None:
        return
    _set_generation_state(session, status, error)
    await db.commit()
    # 通知放 commit 之后：状态没落库就别去铃铛里宣布它。push_notification 自己开
    # 事务且永不抛异常，所以这一行不可能反噬上面刚提交的终态。
    await _notify_generation(session, status, error)


# 已派出的终态落库任务需要强引用，否则事件循环只持弱引用、可能被 GC 提前回收。
_FINALIZERS: set[asyncio.Task] = set()


async def _write_generation_terminal(
    session_id: int,
    status: str,
    error: str | None,
    partial_text: str | None = None,
    reply_stats: dict | None = None,
) -> None:
    """用独立会话写入生成终态，可选一并保存已生成的部分内容。

    独立会话是关键：调用方的 session 可能正处在被取消/待回滚的中间态，复用它写不进去。
    `reply_stats` 是这一轮的模型/供应商/耗时——中断保存下来的半截回复同样要能回答
    "谁答的、跑了多久"，否则历史里只有它没有出处。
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
                        session_id=session_id,
                        role="assistant",
                        content=partial_text,
                        **(reply_stats or {}),
                    )
                )
            _set_generation_state(session, status, error)
            await db.commit()
        except Exception:  # noqa: BLE001  终态落库失败不能再往上抛，否则连日志都留不下
            await db.rollback()
            return
        # 通知在 try 之外、commit 之后：终态没落库就不宣布；且它自己开事务，
        # 绝不能把上面那段"唯一能落库的写入"卷进任何回滚。
        await _notify_generation(session, status, error)


def finalize_generation_detached(
    session_id: int,
    status: str,
    error: str | None = None,
    partial_text: str | None = None,
    reply_stats: dict | None = None,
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
        _write_generation_terminal(
            session_id, status, error, partial_text, reply_stats
        )
    )
    _FINALIZERS.add(task)
    task.add_done_callback(_FINALIZERS.discard)


def _succeeded_provider(diag: dict) -> str | None:
    """取真正答话那条配置的供应商（没连上则 None）。"""
    name = diag.get("succeeded")
    if not name:
        return None
    for attempt in reversed(diag.get("attempts") or []):
        if attempt.get("ok") and attempt.get("name") == name:
            return attempt.get("provider")
    return None


# 上游没给 usage 时写进 `usage_note` 的原因文案。集中在这里定义，**别在调用点现编字符串**
# ——这几个值会被拿去聚合（"哪种上游在漏计量"），措辞一散就没法 group by。
USAGE_NOTE_SILENT = "上游未返回 usage"
USAGE_NOTE_STREAM_UNSUPPORTED = "上游不支持 stream_options"


def _as_token(value) -> int | None:
    """上游报的 token 数一律当**不可信输入**：只认非负整数，其余当没给。

    这不是防御性洁癖：`total_tokens` 被网关写成字符串（`"15"`）或浮点（`15.0`）
    都真实发生过，而 `"15"` 一旦落进 Integer 列，轻则 SQLite 静默存成 15、
    重则 MySQL 报错整轮对话失败。挡在这里，比在每个写入点挡便宜。
    """
    if isinstance(value, bool):  # bool 是 int 的子类，得先挡掉（True 不是 1 个 token）
        return None
    if isinstance(value, int) and value >= 0:
        return value
    if isinstance(value, float) and value >= 0 and value.is_integer():
        return int(value)
    return None


def _normalize_usage(raw) -> dict:
    """把上游的 usage 归一成 `{prompt_tokens, completion_tokens, total_tokens}`。

    两家的形状**只在字段名上不同**，语义一致：

    | | prompt | completion | total |
    |---|---|---|---|
    | OpenAI 兼容 | `prompt_tokens` | `completion_tokens` | `total_tokens` |
    | Anthropic | `input_tokens` | `output_tokens` | **不给** |

    `total` 缺失时按 `prompt + completion` 算 —— 那是对上游**已报**数字做加法，
    不是估算（"没报的 prompt 有多大"那种猜测一律不补）。上游给了 `total` 就**用上游的**：
    某些网关的 total 含缓存命中 / 思考 token，与两项之和并不相等，覆盖它等于篡改事实。

    一个数字都拿不到时返回空 dict（调用方据此记 `usage_note`，而不是记三个 0）。
    """
    if not isinstance(raw, dict):
        return {}
    prompt = _as_token(raw.get("prompt_tokens", raw.get("input_tokens")))
    completion = _as_token(raw.get("completion_tokens", raw.get("output_tokens")))
    total = _as_token(raw.get("total_tokens"))
    if total is None and (prompt is not None or completion is not None):
        total = (prompt or 0) + (completion or 0)
    if prompt is None and completion is None and total is None:
        return {}
    return {
        "prompt_tokens": prompt,
        "completion_tokens": completion,
        "total_tokens": total,
    }


def _record_usage(diag: dict | None, raw, note: str | None = None) -> None:
    """把这一次的 usage 记进 `diag`；拿不到就只记 `note`，**绝不编数字**。

    `diag` 是两条路径共用的旁路（`_call_llm_failover` 与 `_call_llm_stream_failover`
    都收它），所以 usage 走它传递，不需要给两个 failover 函数改签名。
    """
    if diag is None:
        return
    fields = _normalize_usage(raw)
    if fields:
        diag["usage"] = fields
        diag.pop("usage_note", None)
        return
    diag.pop("usage", None)
    if note:
        diag["usage_note"] = note


def _reply_stats(diag: dict, duration_ms: int) -> dict:
    """助手消息要落库的「谁答的 + 多久 + 花了多少 token」（§1.12c）。

    **这是这两条路径的唯一来源**：流式与非流式都必须经它出统计。
    本轮收口前非流式是在 `chat()` 里手写 `model=used_cfg.model if used_cfg else None`
    的 —— 那份重复实现漏掉 token 三列只是时间问题，而"两处实现只改一处"正是本仓
    最反复的病。`tests/test_ai_usage_metering.py` 有源码扫描守卫钉住这件事。

    model 只在真连上时才有值：把"试过的模型名"写成"回答你的模型"，就是给一次
    没调到模型的生成配了张模型的凭证（正文其实是本地降级文案或技能原始输出）。
    耗时无论成败都记——用户问"卡了多久"时那正是唯一有用的数字。
    token 三列同一条纪律：**只在真连上、且上游确实报了 usage 时才有值**，否则留 NULL。
    """
    ok = bool(diag.get("succeeded"))
    usage = diag.get("usage") if ok else None
    # 没连上模型时 tokens 必然空，那是**正常**，不写 note ——
    # 写了会让 `WHERE usage_note IS NOT NULL` 这句"查计量洞"的查询全是噪声。
    usage_note = diag.get("usage_note") if ok else None
    if ok and not usage and usage_note is None:
        # 连上了却没数字、又没人说明原因（例如流到一半断了，`_record_usage` 根本没跑到）。
        # 在这里兜一句，是为了让"**连上了就没理由没有 note**"这条不变量在
        # **唯一来源**处成立，而不是指望每个调用点自觉 —— 否则"计量有洞"这件事
        # 又会退回成一个查不出来的裸 NULL。
        usage_note = USAGE_NOTE_SILENT
    return {
        "model": diag.get("model") if ok else None,
        "provider": _succeeded_provider(diag),
        "duration_ms": duration_ms,
        "prompt_tokens": (usage or {}).get("prompt_tokens"),
        "completion_tokens": (usage or {}).get("completion_tokens"),
        "total_tokens": (usage or {}).get("total_tokens"),
        "usage_note": usage_note,
    }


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
    """Anthropic Messages 协议请求头。与 `_openai_headers` 同一口径：无 key 就不带。

    空 key 必须**省掉整个头**而不是发 `x-api-key: `：cc-switch 本地代理这类反代
    自己注入上游凭据，收到一个空的 x-api-key 会当成"客户端给了错的 Key"直接 401，
    而 401 在 `_call_llm` 里被包成「模型调用失败」，读起来像上游拒绝，
    完全指不到"我们多发了一个空头"这个真因上。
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
    if _requires_key(cfg) and not has_api_key(cfg.api_key):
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
) -> tuple[str, LLMConfig | None]:
    """非流式调用带故障转移（§3.1 新能力）。

    逐候选调用，超时/失败自动切下一个；全部失败才回本地降级。
    返回 (reply, used_cfg)；used_cfg 为 None 表示走了降级文案。

    `diag` 与流式那份**同形**（`attempts` / `succeeded` / `model` / `usage`）：
    调用方据此走同一个 `_reply_stats` 落库，两条路径的统计口径因此不会漂。
    本轮（§1.12c）补上它，是因为非流式原先根本没有 diag，于是"谁答的"只能由
    调用方拿 `used_cfg` 自己判断 —— 那就成了第二份实现。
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
    failures: list[str] = []

    for cfg in candidates:
        try:
            reply = await _call_llm(cfg, messages, diag)
        except Exception as exc:  # noqa: BLE001
            # _call_llm 内部已 try 包裹，这里的异常极罕见（如 DB 层），仍按失败转移
            _note(cfg, False, f"{type(exc).__name__}")
            failures.append(f"{cfg.name}({cfg.provider}): {type(exc).__name__}")
            continue
        # _call_llm 对「需 key 未配」「调用异常」返回的是降级/失败文案，
        # 用前缀区分：失败文案说明这次调用没真正成功，应继续转移。
        if reply.startswith("【模型调用失败】") or reply.startswith("【本地降级模式】"):
            _note(cfg, False, reply)
            failures.append(f"{cfg.name}({cfg.provider}): {reply}")
            continue
        _note(cfg, True)
        if diag is not None:
            diag["succeeded"] = cfg.name
            diag["model"] = cfg.model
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

# 上游响应体摘要上限：中转网关的报错通常带 request id，留够长度才能拿去找网关方对账。
_UPSTREAM_DETAIL_LIMIT = 400


class _UpstreamHTTPError(Exception):
    """上游返回 4xx/5xx —— 消息里**必须带响应体**。

    `httpx.Response.raise_for_status()` 抛出的 `HTTPStatusError` 只写状态码与 URL，
    响应体整个丢掉；而中转网关真正的原因全在响应体里：

        {"error":{"code":"one_hub_error","message":"no available channels after
                  filtering (group=svip model=z-ai/glm-5.2)"}}
        {"code":"invalid_auth","message":"无效的令牌"}
        {"error":{"message":"来自上游渠道的报错: bad response status code 403"}}

    丢了它，用户在对话里只看到「模型调用失败 HTTPStatusError: Server error '429
    Too Many Requests' for url ...」—— 既指不到"模型名这个分组没渠道"，也指不到
    "认证头/协议选错了"，只能反复换 Key 瞎试。带上响应体，这两类真因都是一眼可见的。

    `status_code` 单独留一个属性（而不是让调用方去正则匹配消息里的数字）：
    判断"这个 400 是不是因为上游不认某个字段"必须**精确**，从消息里抠数字迟早
    抠到 URL 里的端口号或模型名里的数字。
    """

    def __init__(self, message: str, status_code: int) -> None:
        super().__init__(message)
        self.status_code = status_code


def _raise_for_upstream(
    resp: httpx.Response, url: str, body: str | None = None
) -> None:
    """4xx/5xx 一律带响应体抛 `_UpstreamHTTPError`；2xx/3xx 什么都不做。

    流式响应必须由调用方先 `await resp.aread()` 把 body 读出来再传进来 —— 流没读完时
    访问 `resp.text` 抛的是 `ResponseNotRead`，那会把真正的错误盖成一个无关异常。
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
    """配置上的单轮生成上限。

    None = 未配置。Anthropic 必填，调用方用 `_ANTHROPIC_DEFAULT_MAX_TOKENS`；
    OpenAI 兼容路径不传该字段，沿用网关默认。非法值当未配置，避免把脏数据发给上游。
    """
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
    """调用 LLM（非流式）。按预设的 protocol 分流：

    - protocol=openai：走 `/chat/completions`（OpenAI / DeepSeek / 通义 / Kimi / GLM /
      豆包 / 硅基流动 / OpenRouter / Ollama / 任意兼容网关，均共用这一分支）。
    - protocol=anthropic：走 Anthropic Messages API `/v1/messages`
      （system 单独传，max_tokens 必填）。

    需要 key 的供应商未配置 api_key 时返回本地降级回复，保证功能可用不报错。

    调用真的成功时把上游 `usage` 记进 `diag`（§1.12c）；上游没给就只记
    `usage_note`，**不按字数估算**（见 `_normalize_usage`）。

    单轮因输出上限被截断时自动续写（OpenAI `finish_reason=length` /
    Anthropic `stop_reason=max_tokens`），上限 `_CONTINUE_MAX_ROUNDS` 轮。
    未配置的 Anthropic max_tokens 仍是 2048，不在这里抬高。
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
    """上游是不是"不认 `stream_options`"才 400 的。

    只认 **400 + 报文里点到这个字段名**。别的 400（模型名写错、余额不足、认证头不对）
    必须原样上抛 —— 借这条路把真错误吞成"重发一次再失败"，用户拿到的原因里会少掉
    第一次那条，而第一次那条往往才是真因。
    """
    return exc.status_code == 400 and "stream_options" in str(exc)


async def _stream_anthropic(
    cfg: LLMConfig,
    messages: list[dict],
    diag: dict | None,
    round_state: dict | None = None,
):
    """Anthropic Messages API 的流式取块（含 usage 采集）。

    Anthropic 不像 OpenAI 那样在收尾给一个 usage 块，而是**分两处**报：

    - `message_start` 的 `message.usage.input_tokens` —— 输入侧，开流就定了；
    - `message_delta` 的 `usage.output_tokens` —— 输出侧，**累计值**，可能发多次。

    所以这里把两半攒到最后一次性 `_record_usage`：中途记的话 `completion_tokens`
    会是"到目前为止"，比不记更容易被误读成总量。

    `stop_reason` 记进 `round_state["truncated"]`，供外层决定要不要续写。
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
    """OpenAI 兼容协议的流式取块（含 usage 采集与**降级重发**）。

    usage 要**额外索要**：默认的流式响应里根本没有 `usage` 字段，必须带
    `stream_options: {"include_usage": true}`，上游才会在 `[DONE]` 之前多发一个
    `choices` 为空、只带 `usage` 的收尾块。

    但本仓面向的是"OpenAI / DeepSeek / 通义 / Kimi / GLM / 豆包 / 硅基流动 /
    OpenRouter / Ollama / **任意兼容网关**"，其中确有不认这个字段的实现，它们会直接
    400。**计量不能把对话打死**，所以那种情况下退一步重发一次不带它的请求，并把
    `usage_note` 记成"上游不支持 stream_options"—— 计量有洞这件事要看得见，
    但不该用"整轮对话失败"来换。

    重发是安全的：400 发生在响应头阶段，**早于任何正文**，此刻一个 chunk 都还没
    yield 出去。`yielded` 那道闸就是保这个前提的——已经吐过字的流不许重发，
    否则用户会看到重复内容。

    `finish_reason` 记进 `round_state["truncated"]`，供外层决定要不要续写。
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
    """流式调用 LLM，逐 token yield 文本片段（非阻塞）。

    - protocol=openai：SSE `stream:true`，每行 `data: {..}`，
      取 `choices[0].delta.content`；末尾 `data: [DONE]`。
    - protocol=anthropic：Anthropic `stream:true`，事件 `content_block_delta`
      取 `delta.text`，`message_stop` 收尾。
    - 需要 key 但未配：走降级文案，按标点切片模拟流式，保证前端流式体验一致。

    yield 出去的每个 chunk 是纯文本增量；调用方负责 SSE 包装。

    两个协议的取块细节（含 usage 采集）已各自拆到 `_stream_anthropic` /
    `_stream_openai`：它们的分支差别不只是字段名，重发策略也只有 openai 那条路需要。

    单轮因输出上限被截断时自动续写，上限 `_CONTINUE_MAX_ROUNDS` 轮。
    未配置的 Anthropic max_tokens 仍是 2048，不在这里抬高。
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
    """流式调用带故障转移（§3.1 新能力）。

    策略：逐候选先尝试取首个有效 chunk（连接阶段），连接成功（拿到正常首块）后锁定该候选，
    把首块及剩余 chunks 全部向下游 yield；若首块是失败/降级标记（说明该候选没真正起来），
    切下一个候选；全部失败才流式下发本地降级文案。

    一旦首个正常 chunk 已 yield，该候选后续若中段异常无法再转移（已向客户端输出），
    只能 yield 失败尾注。这与非流式一致：故障转移只在「尚未向客户端输出有效内容前」成立。

    ``diag`` 传入时逐候选登记尝试结果（name/provider/ok/error），并在锁定候选后置
    ``diag["succeeded"]``。调用方据此把"到底是谁挂了、怎么挂的"写进 generation_error，
    而不必去解析正文里的降级文案。

    ``fallback_on_all_failed=False`` 时全挂不吐降级文案、一个字都不 yield，由调用方
    自己决定说什么——技能轮次要的就是这个：正文已经有技能的真实产出，不能被模板文字盖掉。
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
        it = _call_llm_stream(cfg, messages, diag)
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


