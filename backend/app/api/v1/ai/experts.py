"""AI 领域专家 CRUD：把「系统提示词 + 技能 + 知识库 + 模型偏好」打包成一张专家卡。"""
from __future__ import annotations

import json

from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.v1.auth import require_permission
from app.core.exceptions import NotFoundError
from app.database import get_db
from app.models.ai import AIExpert
from app.models.system import User

router = APIRouter(prefix="/experts")


class AIExpertIn(BaseModel):
    name: str = Field(min_length=1, max_length=128)
    description: str | None = Field(default=None, max_length=2000)
    system_prompt: str = Field(min_length=1)
    # 引用的技能名（与 ChatIn.ref_skills 同域）与知识库 id；JSON 文本落库。
    skill_names: list[str] = []
    kb_ids: list[int] = []
    llm_config_id: int | None = None
    is_default: bool = False


def _decode_list(raw: str | None) -> list:
    if not raw:
        return []
    try:
        val = json.loads(raw)
        return val if isinstance(val, list) else []
    except (TypeError, ValueError):
        return []


def expert_lists(row: AIExpert) -> tuple[list[str], list[int]]:
    """专家行 → (技能名清单, 知识库 id 清单)。"""
    skills = [s for s in _decode_list(row.skill_names) if isinstance(s, str)]
    kbs = [k for k in _decode_list(row.kb_ids) if isinstance(k, int)]
    return skills, kbs


def _expert_view(row: AIExpert) -> dict:
    skills, kbs = expert_lists(row)
    return {
        "id": row.id,
        "name": row.name,
        "description": row.description,
        "system_prompt": row.system_prompt,
        "skill_names": skills,
        "kb_ids": kbs,
        "llm_config_id": row.llm_config_id,
        "is_default": bool(row.is_default),
        "created_by": row.created_by,
        "created_at": row.created_at,
        "updated_at": row.updated_at,
    }


async def _get_owned(db: AsyncSession, expert_id: int, user_id: int) -> AIExpert:
    """只取自己的专家（不存在或非本人一律按不存在处理，避免泄露他人条目）。"""
    row = await db.scalar(
        select(AIExpert).where(AIExpert.id == expert_id, AIExpert.created_by == user_id)
    )
    if row is None:
        raise NotFoundError("领域专家不存在")
    return row


@router.get("")
async def list_experts(
    current: User = Depends(require_permission("ai:chat", aliases=("ai:manage",))),
    db: AsyncSession = Depends(get_db),
):
    rows = (
        await db.execute(
            select(AIExpert)
            .where(AIExpert.created_by == current.id)
            .order_by(AIExpert.is_default.desc(), AIExpert.id.asc())
        )
    ).scalars().all()
    return {"code": 200, "message": "success", "data": [_expert_view(row) for row in rows]}


@router.post("")
async def create_expert(
    data: AIExpertIn,
    current: User = Depends(require_permission("ai:chat", aliases=("ai:manage",))),
    db: AsyncSession = Depends(get_db),
):
    if data.is_default:
        await db.execute(
            update(AIExpert).where(AIExpert.created_by == current.id).values(is_default=0)
        )
    row = AIExpert(
        name=data.name.strip(),
        description=(data.description or "").strip() or None,
        system_prompt=data.system_prompt.strip(),
        skill_names=json.dumps(data.skill_names, ensure_ascii=False) if data.skill_names else None,
        kb_ids=json.dumps(data.kb_ids) if data.kb_ids else None,
        llm_config_id=data.llm_config_id,
        is_default=int(data.is_default),
        created_by=current.id,
    )
    db.add(row)
    await db.commit()
    await db.refresh(row)
    return {"code": 200, "message": "领域专家已创建", "data": _expert_view(row)}


@router.put("/{expert_id}")
async def update_expert(
    expert_id: int,
    data: AIExpertIn,
    current: User = Depends(require_permission("ai:chat", aliases=("ai:manage",))),
    db: AsyncSession = Depends(get_db),
):
    row = await _get_owned(db, expert_id, current.id)
    if data.is_default:
        await db.execute(
            update(AIExpert)
            .where(AIExpert.created_by == current.id, AIExpert.id != expert_id)
            .values(is_default=0)
        )
    row.name = data.name.strip()
    row.description = (data.description or "").strip() or None
    row.system_prompt = data.system_prompt.strip()
    row.skill_names = json.dumps(data.skill_names, ensure_ascii=False) if data.skill_names else None
    row.kb_ids = json.dumps(data.kb_ids) if data.kb_ids else None
    row.llm_config_id = data.llm_config_id
    row.is_default = int(data.is_default)
    await db.commit()
    await db.refresh(row)
    return {"code": 200, "message": "领域专家已更新", "data": _expert_view(row)}


@router.delete("/{expert_id}")
async def delete_expert(
    expert_id: int,
    current: User = Depends(require_permission("ai:chat", aliases=("ai:manage",))),
    db: AsyncSession = Depends(get_db),
):
    row = await _get_owned(db, expert_id, current.id)
    await db.delete(row)
    await db.commit()
    return {"code": 200, "message": "领域专家已删除", "data": {"id": expert_id}}
