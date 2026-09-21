"""AI 对话会话与消息：CRUD、代次重置/停止、SSE 订阅。"""
import json
from datetime import datetime, timedelta, timezone
from typing import Annotated
from fastapi import APIRouter, Depends, Query
from fastapi.responses import StreamingResponse
from pydantic import BaseModel
from sqlalchemy import func, select, update as sa_update
from sqlalchemy.ext.asyncio import AsyncSession
from app.api.v1.auth import require_permission
from app.core.exceptions import ConflictError, NotFoundError
from app.core.sse import SSE_HEADERS
from app.database import get_db
from app.models.ai import ChatMessage, ChatSession, LLMConfig, SkillArtifact
from app.models.system import User
from app.services import chat_runs
from ._shared import _set_generation_state
router = APIRouter()
# ==================== 会话 ====================
async def _get_owned_session(
    db: AsyncSession, session_id: int, user_id: int
) -> ChatSession:
    """只返回当前用户自己的会话；不存在和越权统一按 404 处理。"""
    session = await db.scalar(
        select(ChatSession).where(
            ChatSession.id == session_id, ChatSession.user_id == user_id
        )
    )
    if session is None:
        raise NotFoundError("会话不存在")
    return session


async def _stale_generation_reason(
    db: AsyncSession, session: ChatSession, elapsed: timedelta
) -> str:
    """给残留的 processing 会话写一段**只有事实**的说明。

    旧文案列了三条硬编码猜测（连接超时/流中断/进程重启），三条都可能不是真因，
    读的人拿不到任何可操作信息。这里只陈述能查到的：等了多久、绑的哪个模型配置、
    有没有落下助手回复。真正的失败原因由 _stream_chat 写进 generation_error，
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
    current: User = Depends(require_permission("ai:manage")), db: AsyncSession = Depends(get_db)
):
    """当前用户的会话列表（含消息数）。"""
    result = await db.execute(
        select(ChatSession)
        .where(ChatSession.user_id == current.id)
        .order_by(ChatSession.id.desc())
    )
    sessions = result.scalars().all()
    message_counts = dict(
        (
            await db.execute(
                select(ChatMessage.session_id, func.count(ChatMessage.id))
                .join(ChatSession, ChatSession.id == ChatMessage.session_id)
                .where(ChatSession.user_id == current.id)
                .group_by(ChatMessage.session_id)
            )
        ).all()
    )
    out = []
    repaired_stale = False
    live_ids = chat_runs.live_session_ids()
    for s in sessions:
        generation_status = s.generation_status or "idle"
        generation_error = s.generation_error
        if (
            generation_status == "processing"
            and s.generation_started_at
            # 本进程确实有后台 run 在跑 → 无论跑了多久都不许改判。生成搬到后台之后
            # "超过 10 分钟"不再等于"卡住了"：一次长技能 + 长回答真的能跑那么久，
            # 看门狗在这种情况下改判 failed 是在给一个正常进行中的生成盖假章。
            and s.id not in live_ids
        ):
            started_at = s.generation_started_at
            elapsed = datetime.now(timezone.utc) - started_at
            # 阈值取 10 分钟而非 2 分钟：正常中断/失败/客户端断连现在都会由
            # _stream_chat 与启动清扫立即写终态，看门狗只用来兜"进程被硬杀、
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
                "message_count": message_counts.get(s.id, 0),
                "created_at": s.created_at.isoformat() if s.created_at else None,
                "generation_status": generation_status,
                "generation_error": generation_error,
                "generation_started_at": (
                    s.generation_started_at.isoformat()
                    if s.generation_started_at
                    else None
                ),
                # 本进程内**此刻**有没有后台生成在跑。前端据此决定要不要挂 SSE 补齐输出，
                # 与 generation_status 不是一回事：进程重启后状态位可能还写着 processing，
                # 但那条 run 已经随进程没了（live=False，启动清扫会把状态改判）。
                "live": s.id in live_ids,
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
    current: User = Depends(require_permission("ai:manage")),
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
            "live": False,
        },
    }


@router.delete("/sessions/{session_id}")
async def delete_session(
    session_id: int,
    current: User = Depends(require_permission("ai:manage")),
    db: AsyncSession = Depends(get_db),
):
    """删除会话（级联删除消息，但产物解耦保留：置空 session_id）。"""
    s = await _get_owned_session(db, session_id, current.id)
    if chat_runs.live_run(session_id) is not None:
        raise ConflictError("会话正在生成中，请先停止生成，等待状态收口后再删除")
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
    current: User = Depends(require_permission("ai:manage")),
    db: AsyncSession = Depends(get_db),
):
    """手动解除会话的「处理中」状态（前端「终止并重置」按钮）。

    存在的意义：即使后端把终态写漏了（进程被硬杀、极端竞态），用户也不必等看门狗
    到点，一键就能继续用这个会话。已生成的消息一律不动，只改状态位。

    生成搬到后台之后，这里**必须先取消 run**：只翻状态位的话，那条后台任务还在跑，
    几秒后它自己的终态又会把 processing/aborted 覆盖回去，用户看到状态自己弹回去。
    """
    s = await _get_owned_session(db, session_id, current.id)
    cancelled = chat_runs.cancel(session_id) is not None
    previous = s.generation_status or "idle"
    if previous != "processing":
        # 已是终态：仅清空状态位，返回原状态供前端提示
        _set_generation_state(s, "idle", None)
        await db.commit()
        return {
            "code": 200,
            "message": "该会话本就不在处理中，已重置",
            "data": {
                "id": session_id,
                "previous_status": previous,
                "cancelled_run": cancelled,
            },
        }

    elapsed = timedelta(0)
    if s.generation_started_at:
        # UTCDateTime 保证出库即带时区，直接减不会 TypeError
        elapsed = datetime.now(timezone.utc) - s.generation_started_at
    if cancelled:
        # 真取消了后台任务：终态由 _stream_chat 的 CancelledError 分支写（它才知道
        # 已经生成了多少字、要不要保留半截回复）。这里绝不能抢着写，否则两边互相覆盖。
        return {
            "code": 200,
            "message": "已终止正在运行的生成",
            "data": {
                "id": session_id,
                "previous_status": previous,
                "elapsed_seconds": round(elapsed.total_seconds()),
                "cancelled_run": True,
                "generation_error": None,
            },
        }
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
            "cancelled_run": False,
            "generation_error": s.generation_error,
        },
    }


@router.get("/sessions/{session_id}/stream")
async def attach_session_stream(
    session_id: int,
    from_index: Annotated[int, Query(alias="from", ge=0)] = 0,
    current: User = Depends(require_permission("ai:manage")),
    db: AsyncSession = Depends(get_db),
):
    """重新挂上某会话的后台生成流（切回页面 / 刷新后补齐已产出的内容）。

    `from` 是帧下标：0 = 从头重放（前端切会话时用，最省心且不会漏字），
    大于 0 = 只要增量（网络抖动后续传）。没有 run 时不吊着连接，
    立刻回一帧 ``{"live": false}`` + ``[DONE]``——前端才能把"没在跑"和"在跑"分开，
    而不是靠等超时去猜。
    """
    await _get_owned_session(db, session_id, current.id)
    return StreamingResponse(
        chat_runs.subscribe(session_id, from_index),
        media_type="text/event-stream",
        headers=SSE_HEADERS,
    )


@router.post("/sessions/{session_id}/stop")
async def stop_session_generation(
    session_id: int,
    current: User = Depends(require_permission("ai:manage")),
    db: AsyncSession = Depends(get_db),
):
    """停止某会话正在跑的后台生成。

    生成在后台之后，前端 abort 掉 SSE 请求**不再等于**停止生成（那只是退订），
    所以"停止"必须是一个真的服务端动作。已生成的部分照样保留（由 _stream_chat
    的取消分支落库），不做丢弃。
    """
    session = await _get_owned_session(db, session_id, current.id)
    run = chat_runs.cancel(session_id)
    if run is not None:
        return {
            "code": 200,
            "message": "已停止生成（已产出的内容会保留）",
            "data": {"id": session_id, "stopped": True, "run_id": run.run_id},
        }
    # 没有活跃 run。若状态位还挂着 processing，说明那条 run 已随进程重启消失，
    # 顺手解除——不解除的话用户按了停止却什么都没变，只能等看门狗。
    if (session.generation_status or "idle") == "processing":
        _set_generation_state(
            session,
            "aborted",
            "点击停止时后端已没有正在运行的生成任务（后端进程在生成期间重启过），"
            "「处理中」状态已解除，可直接重发",
        )
        await db.commit()
        return {
            "code": 200,
            "message": "后端没有正在运行的生成，已解除「处理中」状态",
            "data": {"id": session_id, "stopped": False, "reset": True},
        }
    return {
        "code": 200,
        "message": "该会话当前没有正在运行的生成",
        "data": {"id": session_id, "stopped": False, "reset": False},
    }


@router.get("/sessions/{session_id}/messages")
async def list_messages(
    session_id: int,
    current: User = Depends(require_permission("ai:manage")),
    db: AsyncSession = Depends(get_db),
):
    """会话消息列表。"""
    await _get_owned_session(db, session_id, current.id)
    result = await db.execute(
        select(ChatMessage)
        .where(ChatMessage.session_id == session_id)
        .order_by(ChatMessage.id)
    )
    out = []
    for m in result.scalars().all():
        # 模型字段为 meta（JSON: {"files":[],"kb":[],"skills":[]}）。
        # 同时回 meta（完整）与 attachments（仅 files 的 name，兼容旧前端类型）。
        try:
            meta_obj = json.loads(m.meta) if m.meta else None
        except (TypeError, ValueError):
            meta_obj = None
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
                # 这一轮真答话的模型与耗时（只有 assistant 消息有值）。
                # model 为 null 表示那一轮没有任何模型连上——前端要照实显示
                #「无模型收口」，不能拿会话绑定的配置名顶上去。
                "model": m.model,
                "provider": m.provider,
                "duration_ms": m.duration_ms,
                "created_at": m.created_at.isoformat() if m.created_at else None,
            }
        )
    return {"code": 200, "message": "success", "data": out}
