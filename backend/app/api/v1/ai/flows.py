"""AI 流程模板：把跑成的任务计划沉淀成模板，从模板一键发起同构新任务（多 Agent 复用）。"""
from __future__ import annotations

import asyncio
import json

from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.v1.auth import require_permission
from app.core.exceptions import NotFoundError
from app.database import get_db
from app.models.ai import AIChatTask, AIFlow, ChatSession
from app.models.system import User

from .tasks import _MAX_STEPS, _normalize_steps, _task_runs, _pop_run, _task_view, _execute

router = APIRouter(prefix="/flows")


class FlowStepIn(BaseModel):
    title: str = Field(min_length=1, max_length=200)
    expert_id: int | None = None
    parallel_group: int | None = None
    depends_on: list[int] | None = None


class AIFlowIn(BaseModel):
    name: str = Field(min_length=1, max_length=128)
    description: str | None = Field(default=None, max_length=2000)
    steps: list[FlowStepIn] = Field(min_length=1)


class AIFlowFromTaskIn(BaseModel):
    name: str = Field(min_length=1, max_length=128)
    description: str | None = Field(default=None, max_length=2000)


class AIFlowRunIn(BaseModel):
    goal: str = Field(min_length=1)
    llm_config_id: int | None = None
    session_id: int | None = None
    project_id: int | None = None


def _decode_flow_steps(raw: str | None) -> list[dict]:
    if not raw:
        return []
    try:
        data = json.loads(raw)
        steps = data.get("steps") if isinstance(data, dict) else None
        return steps if isinstance(steps, list) else []
    except (TypeError, ValueError):
        return []


def _flow_view(row: AIFlow) -> dict:
    return {
        "id": row.id,
        "name": row.name,
        "description": row.description,
        "steps": _decode_flow_steps(row.steps_json),
        "created_by": row.created_by,
        "created_at": row.created_at,
        "updated_at": row.updated_at,
    }


async def _get_owned(db: AsyncSession, flow_id: int, user_id: int) -> AIFlow:
    row = await db.scalar(
        select(AIFlow).where(AIFlow.id == flow_id, AIFlow.created_by == user_id)
    )
    if row is None:
        raise NotFoundError("流程模板不存在")
    return row


@router.get("")
async def list_flows(
    current: User = Depends(require_permission("ai:chat", aliases=("ai:manage",))),
    db: AsyncSession = Depends(get_db),
):
    rows = (
        await db.scalars(
            select(AIFlow).where(AIFlow.created_by == current.id).order_by(AIFlow.id.desc())
        )
    ).all()
    return {"code": 200, "message": "success", "data": [_flow_view(r) for r in rows]}


@router.post("")
async def create_flow(
    data: AIFlowIn,
    current: User = Depends(require_permission("ai:chat", aliases=("ai:manage",))),
    db: AsyncSession = Depends(get_db),
):
    steps = _normalize_steps(
        [{"title": s.title, "expert_id": s.expert_id, "parallel_group": s.parallel_group, "depends_on": s.depends_on}
         for s in data.steps[:_MAX_STEPS]]
    )
    row = AIFlow(
        name=data.name.strip(),
        description=(data.description or "").strip() or None,
        steps_json=json.dumps({"steps": steps}, ensure_ascii=False),
        created_by=current.id,
    )
    db.add(row)
    await db.commit()
    await db.refresh(row)
    return {"code": 200, "message": "流程模板已创建", "data": _flow_view(row)}


@router.put("/{flow_id}")
async def update_flow(
    flow_id: int,
    data: AIFlowIn,
    current: User = Depends(require_permission("ai:chat", aliases=("ai:manage",))),
    db: AsyncSession = Depends(get_db),
):
    row = await _get_owned(db, flow_id, current.id)
    steps = _normalize_steps(
        [{"title": s.title, "expert_id": s.expert_id, "parallel_group": s.parallel_group, "depends_on": s.depends_on}
         for s in data.steps[:_MAX_STEPS]]
    )
    row.name = data.name.strip()
    row.description = (data.description or "").strip() or None
    row.steps_json = json.dumps({"steps": steps}, ensure_ascii=False)
    await db.commit()
    await db.refresh(row)
    return {"code": 200, "message": "流程模板已更新", "data": _flow_view(row)}


@router.delete("/{flow_id}")
async def delete_flow(
    flow_id: int,
    current: User = Depends(require_permission("ai:chat", aliases=("ai:manage",))),
    db: AsyncSession = Depends(get_db),
):
    row = await _get_owned(db, flow_id, current.id)
    await db.delete(row)
    await db.commit()
    return {"code": 200, "message": "流程模板已删除", "data": {"id": flow_id}}


@router.post("/from-task/{task_id}")
async def flow_from_task(
    task_id: int,
    data: AIFlowFromTaskIn,
    current: User = Depends(require_permission("ai:chat", aliases=("ai:manage",))),
    db: AsyncSession = Depends(get_db),
):
    """把已跑任务的计划沉淀成模板：保留步骤标题 + 每步专家分工 + 并行组标记，丢掉执行产物。"""
    task = await db.scalar(
        select(AIChatTask).where(AIChatTask.id == task_id, AIChatTask.created_by == current.id)
    )
    if task is None:
        raise NotFoundError("任务不存在")
    try:
        plan = json.loads(task.plan_json or "{}")
    except (TypeError, ValueError):
        plan = {}
    raw_steps = plan.get("steps") if isinstance(plan, dict) else None
    if not isinstance(raw_steps, list) or not raw_steps:
        raise NotFoundError("任务没有可沉淀的执行计划")
    steps = _normalize_steps(
        [
            {
                "title": s.get("title") if isinstance(s, dict) else str(s),
                "expert_id": s.get("expert_id") if isinstance(s, dict) else None,
                "parallel_group": s.get("parallel_group") if isinstance(s, dict) else None,
                "depends_on": s.get("depends_on") if isinstance(s, dict) else None,
            }
            for s in raw_steps[:_MAX_STEPS]
        ]
    )
    row = AIFlow(
        name=data.name.strip(),
        description=(data.description or "").strip() or None,
        steps_json=json.dumps({"steps": steps}, ensure_ascii=False),
        created_by=current.id,
    )
    db.add(row)
    await db.commit()
    await db.refresh(row)
    return {"code": 200, "message": "流程模板已从任务沉淀", "data": _flow_view(row)}


@router.post("/{flow_id}/run")
async def run_flow(
    flow_id: int,
    data: AIFlowRunIn,
    current: User = Depends(require_permission("ai:chat", aliases=("ai:manage",))),
    db: AsyncSession = Depends(get_db),
):
    """从模板发起任务：直接采用模板步骤（跳过 LLM 规划），expert 分工与并行组一并生效。"""
    flow = await _get_owned(db, flow_id, current.id)
    if data.session_id:
        s = await db.scalar(
            select(ChatSession).where(
                ChatSession.id == data.session_id, ChatSession.user_id == current.id
            )
        )
        if s is None:
            raise NotFoundError("会话不存在")
    steps_override = _decode_flow_steps(flow.steps_json)
    if not steps_override:
        raise NotFoundError("模板步骤为空，无法发起任务")
    row = AIChatTask(
        session_id=data.session_id,
        goal=data.goal.strip(),
        plan_json=json.dumps({"steps": []}, ensure_ascii=False),
        status="planning",
        project_id=data.project_id,
        flow_id=flow.id,
        created_by=current.id,
    )
    db.add(row)
    await db.commit()
    await db.refresh(row)
    task = asyncio.create_task(
        _execute(
            row.id,
            goal=row.goal,
            expert_id=None,
            llm_config_id=data.llm_config_id,
            session_id=data.session_id,
            user_id=current.id,
            steps_override=steps_override,
        )
    )
    _task_runs[row.id] = task
    task.add_done_callback(lambda _t, tid=row.id: _pop_run(tid))
    return {"code": 200, "message": "任务已从模板发起并开始执行", "data": _task_view(row)}
