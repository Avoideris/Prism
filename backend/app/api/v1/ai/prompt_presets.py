"""AI 对话预设提示词：CRUD（选中后注入本轮 system prompt）。"""
from __future__ import annotations

from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.v1.auth import require_permission
from app.core.exceptions import NotFoundError
from app.database import get_db
from app.models.ai import PromptPreset
from app.models.system import User

router = APIRouter(prefix="/prompt-presets")


class PromptPresetIn(BaseModel):
    name: str = Field(min_length=1, max_length=128)
    content: str = Field(min_length=1)
    is_default: bool = False


def _preset_view(row: PromptPreset) -> dict:
    return {
        "id": row.id,
        "name": row.name,
        "content": row.content,
        "is_default": bool(row.is_default),
        "created_by": row.created_by,
        "created_at": row.created_at,
        "updated_at": row.updated_at,
    }


async def _get_owned(db: AsyncSession, preset_id: int, user_id: int) -> PromptPreset:
    """只取自己的预设（不存在或非本人一律按不存在处理，避免泄露他人条目）。"""
    row = await db.scalar(
        select(PromptPreset).where(
            PromptPreset.id == preset_id, PromptPreset.created_by == user_id
        )
    )
    if row is None:
        raise NotFoundError("预设提示词不存在")
    return row


@router.get("")
async def list_prompt_presets(
    current: User = Depends(require_permission("ai:chat", aliases=("ai:manage",))),
    db: AsyncSession = Depends(get_db),
):
    rows = (
        await db.execute(
            select(PromptPreset)
            .where(PromptPreset.created_by == current.id)
            .order_by(PromptPreset.is_default.desc(), PromptPreset.id.asc())
        )
    ).scalars().all()
    return {"code": 200, "message": "success", "data": [_preset_view(row) for row in rows]}


@router.post("")
async def create_prompt_preset(
    data: PromptPresetIn,
    current: User = Depends(require_permission("ai:chat", aliases=("ai:manage",))),
    db: AsyncSession = Depends(get_db),
):
    if data.is_default:
        await db.execute(
            update(PromptPreset)
            .where(PromptPreset.created_by == current.id)
            .values(is_default=0)
        )
    row = PromptPreset(
        name=data.name.strip(),
        content=data.content.strip(),
        is_default=int(data.is_default),
        created_by=current.id,
    )
    db.add(row)
    await db.commit()
    await db.refresh(row)
    return {"code": 200, "message": "预设提示词已创建", "data": _preset_view(row)}


@router.put("/{preset_id}")
async def update_prompt_preset(
    preset_id: int,
    data: PromptPresetIn,
    current: User = Depends(require_permission("ai:chat", aliases=("ai:manage",))),
    db: AsyncSession = Depends(get_db),
):
    row = await _get_owned(db, preset_id, current.id)
    if data.is_default:
        await db.execute(
            update(PromptPreset)
            .where(PromptPreset.created_by == current.id, PromptPreset.id != preset_id)
            .values(is_default=0)
        )
    row.name = data.name.strip()
    row.content = data.content.strip()
    row.is_default = int(data.is_default)
    await db.commit()
    await db.refresh(row)
    return {"code": 200, "message": "预设提示词已更新", "data": _preset_view(row)}


@router.delete("/{preset_id}")
async def delete_prompt_preset(
    preset_id: int,
    current: User = Depends(require_permission("ai:chat", aliases=("ai:manage",))),
    db: AsyncSession = Depends(get_db),
):
    row = await _get_owned(db, preset_id, current.id)
    await db.delete(row)
    await db.commit()
    return {"code": 200, "message": "预设提示词已删除", "data": {"id": preset_id}}
