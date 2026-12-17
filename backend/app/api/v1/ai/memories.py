"""AI 跨会话记忆：查看 / 手动新增 / 编辑 / 删除 + 全局开关。"""
from __future__ import annotations

from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.v1.auth import require_permission
from app.core.exceptions import NotFoundError
from app.database import get_db
from app.models.ai import AppSetting, UserMemory
from app.models.system import User
from app.services import memory as memory_svc

router = APIRouter(prefix="/memories")


class MemoryIn(BaseModel):
    content: str = Field(min_length=1, max_length=500)


class MemoryToggleIn(BaseModel):
    enabled: bool = True


def _memory_view(row: UserMemory) -> dict:
    return {
        "id": row.id,
        "content": row.content,
        "is_manual": bool(row.is_manual),
        "created_at": row.created_at,
        "updated_at": row.updated_at,
    }


async def _get_owned(db: AsyncSession, memory_id: int, user_id: int) -> UserMemory:
    """只取自己的条目（不存在或非本人一律按不存在处理，避免泄露他人记忆）。"""
    row = await db.get(UserMemory, memory_id)
    if row is None or row.user_id != user_id:
        raise NotFoundError("记忆条目不存在")
    return row


@router.get("")
async def list_memories(
    current: User = Depends(require_permission("ai:chat", aliases=("ai:manage",))),
    db: AsyncSession = Depends(get_db),
):
    rows = list(
        (
            await db.scalars(
                select(UserMemory)
                .where(UserMemory.user_id == current.id)
                .order_by(UserMemory.id)
            )
        ).all()
    )
    return {
        "items": [_memory_view(r) for r in rows],
        "enabled": await memory_svc.memory_enabled(db),
    }


@router.post("")
async def add_memory(
    payload: MemoryIn,
    current: User = Depends(require_permission("ai:chat", aliases=("ai:manage",))),
    db: AsyncSession = Depends(get_db),
):
    row = UserMemory(user_id=current.id, content=payload.content, is_manual=1)
    db.add(row)
    await db.commit()
    await db.refresh(row)
    return _memory_view(row)


@router.put("/toggle")
async def toggle_memory(
    payload: MemoryToggleIn,
    current: User = Depends(require_permission("ai:chat", aliases=("ai:manage",))),
    db: AsyncSession = Depends(get_db),
):
    row = await db.scalar(
        select(AppSetting).where(AppSetting.key == "ai_memory_enabled")
    )
    if row is None:
        row = AppSetting(key="ai_memory_enabled", value="")
        db.add(row)
    row.value = "1" if payload.enabled else "0"
    await db.commit()
    return {"enabled": payload.enabled}


@router.put("/{memory_id}")
async def update_memory(
    memory_id: int,
    payload: MemoryIn,
    current: User = Depends(require_permission("ai:chat", aliases=("ai:manage",))),
    db: AsyncSession = Depends(get_db),
):
    row = await _get_owned(db, memory_id, current.id)
    row.content = payload.content
    await db.commit()
    await db.refresh(row)
    return _memory_view(row)


@router.delete("/{memory_id}")
async def delete_memory(
    memory_id: int,
    current: User = Depends(require_permission("ai:chat", aliases=("ai:manage",))),
    db: AsyncSession = Depends(get_db),
):
    row = await _get_owned(db, memory_id, current.id)
    await db.delete(row)
    await db.commit()
    return {"ok": True}
