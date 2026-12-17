"""AI 跨会话记忆：每晚自动提取 + 发送时注入。

对标 WorkBuddy 的「记忆」：从对话历史自动抽取事实/偏好/关系/跟进事项，
沉淀成 user_memories 条目；后续对话按用户注入到 system prompt。
"""
from __future__ import annotations

import asyncio
import json
import re
from datetime import datetime, timedelta, timezone

from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.database import async_session_maker
from app.models.ai import ChatMessage, ChatSession, UserMemory
from app.models.system import User

# 单用户记忆条目上限（防止无限膨胀）。
MAX_ITEMS_PER_USER = 50
# 提取输入的历史字符上限（控制 LLM 输入量）。
MAX_HISTORY_CHARS = 8000

_EXTRACT_PROMPT = (
    "你是记忆提取器。从以下对话历史中提取关于用户的、有长期参考价值的记忆条目"
    "（事实信息、偏好习惯、人物关系、近期跟进事项等）。\n"
    "规则：\n"
    "1. 每条记忆必须是一句简短、独立、不含代词歧义的中文陈述。\n"
    "2. 只提取用户本人相关的信息，不要提取一次性任务细节或平台操作步骤。\n"
    "3. 如果没有值得长期记住的内容，返回空数组 []。\n"
    "4. 严格只返回 JSON 数组，形如 [\"…\", \"…\"]，不要输出任何其他文字或围栏。\n\n"
    "对话历史：\n"
)


def _parse_memory_list(text: str | None) -> list[str]:
    """从 LLM 输出里解析记忆条目数组（容忍 ```json 围栏与前后杂音）。"""
    if not text:
        return []
    text = text.strip()
    m = re.search(r"\[.*\]", text, re.DOTALL)
    if not m:
        return []
    try:
        data = json.loads(m.group(0))
    except json.JSONDecodeError:
        return []
    if not isinstance(data, list):
        return []
    out: list[str] = []
    for item in data:
        if isinstance(item, str):
            s = item.strip()
            if s and len(s) <= 500:
                out.append(s)
    return out[:MAX_ITEMS_PER_USER]


async def extract_for_user(db: AsyncSession, user_id: int) -> int:
    """扫描某用户近 24h 的 user 消息，提取记忆并整体替换自动条目。返回新条目数。"""
    since = datetime.now(timezone.utc) - timedelta(hours=24)
    session_ids = list(
        (
            await db.scalars(
                select(ChatSession.id).where(
                    ChatSession.user_id == user_id,
                    ChatSession.updated_at >= since,
                )
            )
        ).all()
    )
    if not session_ids:
        return 0
    rows = list(
        (
            await db.scalars(
                select(ChatMessage.content)
                .where(
                    ChatMessage.session_id.in_(session_ids),
                    ChatMessage.role == "user",
                )
                .order_by(ChatMessage.id.desc())
                .limit(200)
            )
        ).all()
    )
    if not rows:
        return 0
    history = "\n".join(f"- {c}" for c in reversed(rows))
    if len(history) > MAX_HISTORY_CHARS:
        history = history[-MAX_HISTORY_CHARS:]

    from app.api.v1.ai.llm_client import _call_llm_failover

    try:
        reply, _used = await _call_llm_failover(
            db,
            None,
            [{"role": "user", "content": _EXTRACT_PROMPT + history}],
            attempt_timeout_sec=60,
        )
    except Exception as exc:  # noqa: BLE001
        print(f"[warn] memory extract LLM failed for user {user_id}: {exc}", flush=True)
        return 0

    items = _parse_memory_list(reply)
    if not items:
        return 0
    # 整体替换自动条目（is_manual=0），手动条目（is_manual=1）保留。
    await db.execute(
        delete(UserMemory).where(
            UserMemory.user_id == user_id,
            UserMemory.is_manual == 0,
        )
    )
    for content in items:
        db.add(UserMemory(user_id=user_id, content=content, is_manual=0))
    return len(items)


async def extract_memories_loop(interval_sec: float = 3600.0) -> None:
    """常驻循环：每小时醒来一次，若已过当天 02:30 且当天尚未跑过则执行一轮全量提取。"""
    last_run_date: str | None = None
    while True:
        await asyncio.sleep(interval_sec)
        now = datetime.now()
        if now.hour < 2 or (now.hour == 2 and now.minute < 30):
            continue
        today = now.strftime("%Y-%m-%d")
        if last_run_date == today:
            continue
        try:
            async with async_session_maker() as db:
                user_ids = list((await db.scalars(select(User.id))).all())
                total = 0
                for uid in user_ids:
                    total += await extract_for_user(db, uid)
                await db.commit()
            last_run_date = today
            print(
                f"[ok] memory extract: {total} item(s) across {len(user_ids)} user(s)",
                flush=True,
            )
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001 单轮失败不能结束常驻循环
            print(f"[warn] memory extract failed (non-fatal): {exc}", flush=True)


async def memory_context(db: AsyncSession, user_id: int) -> str:
    """返回注入用的记忆文本（无记忆则返回空串）。"""
    rows = list(
        (
            await db.scalars(
                select(UserMemory.content)
                .where(UserMemory.user_id == user_id)
                .order_by(UserMemory.id)
                .limit(MAX_ITEMS_PER_USER)
            )
        ).all()
    )
    if not rows:
        return ""
    return "\n".join(f"- {c}" for c in rows)


async def memory_enabled(db: AsyncSession) -> bool:
    """全局开关（app_settings 的 ai_memory_enabled，缺省视为开启）。"""
    from app.models.ai import AppSetting

    row = await db.scalar(
        select(AppSetting).where(AppSetting.key == "ai_memory_enabled")
    )
    if row is None or row.value is None:
        return True
    return row.value.strip().lower() not in ("0", "false", "no", "off")
