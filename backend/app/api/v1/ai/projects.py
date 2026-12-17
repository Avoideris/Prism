"""AI 协同项目：把多个多专家任务聚到一个目标下，看板式汇总进度（列表/创建/归档/删除）。"""
from __future__ import annotations

from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.v1.auth import require_permission
from app.core.exceptions import NotFoundError
from app.database import get_db
from app.models.ai import AIChatTask, AIProject
from app.models.system import User

from .tasks import _task_view

router = APIRouter(prefix="/projects")


class AIProjectIn(BaseModel):
    name: str = Field(min_length=1, max_length=128)
    description: str | None = Field(default=None, max_length=2000)


def _project_view(row: AIProject, tasks: list[AIChatTask] | None = None) -> dict:
    out = {
        "id": row.id,
        "name": row.name,
        "description": row.description,
        "status": row.status,
        "created_by": row.created_by,
        "created_at": row.created_at,
        "updated_at": row.updated_at,
    }
    if tasks is not None:
        done = sum(1 for t in tasks if t.status in ("completed",))
        running = sum(1 for t in tasks if t.status in ("planning", "running"))
        failed = sum(1 for t in tasks if t.status in ("failed", "aborted"))
        out["task_count"] = len(tasks)
        out["task_done"] = done
        out["task_running"] = running
        out["task_failed"] = failed
    return out


async def _get_owned(db: AsyncSession, project_id: int, user_id: int) -> AIProject:
    """只取自己的项目（不存在或非本人一律按不存在处理）。"""
    row = await db.scalar(
        select(AIProject).where(AIProject.id == project_id, AIProject.created_by == user_id)
    )
    if row is None:
        raise NotFoundError("协同项目不存在")
    return row


@router.get("")
async def list_projects(
    current: User = Depends(require_permission("ai:chat", aliases=("ai:manage",))),
    db: AsyncSession = Depends(get_db),
):
    """项目列表（含各自任务的进度汇总，一次性取齐，避免 N+1）。"""
    rows = (
        await db.scalars(
            select(AIProject)
            .where(AIProject.created_by == current.id, AIProject.status != "archived")
            .order_by(AIProject.id.desc())
        )
    ).all()
    if rows:
        tasks = (
            await db.scalars(
                select(AIChatTask)
                .where(
                    AIChatTask.project_id.in_([r.id for r in rows]),
                    AIChatTask.created_by == current.id,
                )
                .order_by(AIChatTask.id.desc())
            )
        ).all()
        by_project: dict[int, list[AIChatTask]] = {}
        for t in tasks:
            by_project.setdefault(t.project_id, []).append(t)
    else:
        by_project = {}
    return {
        "code": 200,
        "message": "success",
        "data": [_project_view(r, by_project.get(r.id, [])) for r in rows],
    }


@router.post("")
async def create_project(
    data: AIProjectIn,
    current: User = Depends(require_permission("ai:chat", aliases=("ai:manage",))),
    db: AsyncSession = Depends(get_db),
):
    row = AIProject(
        name=data.name.strip(),
        description=(data.description or "").strip() or None,
        status="active",
        created_by=current.id,
    )
    db.add(row)
    await db.commit()
    await db.refresh(row)
    return {"code": 200, "message": "协同项目已创建", "data": _project_view(row, [])}


@router.put("/{project_id}")
async def update_project(
    project_id: int,
    data: AIProjectIn,
    current: User = Depends(require_permission("ai:chat", aliases=("ai:manage",))),
    db: AsyncSession = Depends(get_db),
):
    row = await _get_owned(db, project_id, current.id)
    row.name = data.name.strip()
    row.description = (data.description or "").strip() or None
    await db.commit()
    await db.refresh(row)
    return {"code": 200, "message": "协同项目已更新", "data": _project_view(row)}


@router.post("/{project_id}/archive")
async def archive_project(
    project_id: int,
    current: User = Depends(require_permission("ai:chat", aliases=("ai:manage",))),
    db: AsyncSession = Depends(get_db),
):
    row = await _get_owned(db, project_id, current.id)
    row.status = "archived"
    await db.commit()
    await db.refresh(row)
    return {"code": 200, "message": "协同项目已归档（任务记录保留）", "data": _project_view(row)}


@router.delete("/{project_id}")
async def delete_project(
    project_id: int,
    current: User = Depends(require_permission("ai:chat", aliases=("ai:manage",))),
    db: AsyncSession = Depends(get_db),
):
    """删项目本身；任务不动（project_id 被 SET NULL，任务记录保留为普通任务）。"""
    row = await _get_owned(db, project_id, current.id)
    await db.delete(row)
    await db.commit()
    return {"code": 200, "message": "协同项目已删除（任务保留为独立任务）", "data": {"id": project_id}}


@router.get("/{project_id}/tasks")
async def project_tasks(
    project_id: int,
    current: User = Depends(require_permission("ai:chat", aliases=("ai:manage",))),
    db: AsyncSession = Depends(get_db),
):
    await _get_owned(db, project_id, current.id)
    rows = (
        await db.scalars(
            select(AIChatTask)
            .where(AIChatTask.project_id == project_id, AIChatTask.created_by == current.id)
            .order_by(AIChatTask.id.desc())
            .limit(200)
        )
    ).all()
    return {"code": 200, "message": "success", "data": [_task_view(t) for t in rows]}
