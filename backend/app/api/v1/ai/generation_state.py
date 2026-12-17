"""AI 生成的终态机、站内通知与 usage/diag 归一，从 _shared 拆出。"""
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
