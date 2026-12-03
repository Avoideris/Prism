"""AI 测试工坊的用例执行、登录预检和冒烟流程。"""
from __future__ import annotations

import asyncio
import json

from fastapi import APIRouter, Depends
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.v1.auth import require_permission
from app.core.exceptions import ConflictError, NotFoundError
from app.database import get_db
from app.models.ai_testing import AITestCaseDraft, AITestCredential, AITestJob
from app.models.system import User
from app.services import exec_queue
from app.services.ai_test_factory import job_to_dict
from app.services.exec_engine import build_plan, create_record
from app.services.ui_case_safety import has_login_placeholder


router = APIRouter()


async def _owned_job(db: AsyncSession, job_id: int, current: User) -> AITestJob:
    job = await db.get(AITestJob, job_id)
    if not job or (not current.is_superuser and job.created_by != current.id):
        raise NotFoundError("AI 测试任务不存在")
    return job


async def _queue_workshop_execution(job: AITestJob, case_ids: list[int], current: User, db: AsyncSession, *, mode: str) -> dict:
    if not case_ids:
        raise ConflictError("没有可执行的已发布工坊用例")
    plan = await build_plan(db, case_ids=case_ids)
    record = await create_record(
        db, plan, name=f"AI 工坊 [{job.id}]：{job.name}" if mode == "run" else f"AI 工坊 [{job.id}] 登录预检：{job.name}",
        triggered_by="ai-workshop" if mode == "run" else "ai-precheck", status="queued",
    )
    await exec_queue.enqueue(
        db, record, plan_args={"case_ids": case_ids, "suite_id": None, "env_id": None},
        workers=1, user_id=current.id,
    )
    await db.commit()
    if not exec_queue.queue_enabled():
        asyncio.create_task(exec_queue.run_detached(record.id))
    return {"code": 200, "message": "已进入测试执行队列", "data": {"record_id": record.id, "status": record.status}}


@router.post("/jobs/{job_id}/run-cases")
async def run_workshop_cases(
    job_id: int,
    current: User = Depends(require_permission("case:manage")),
    _: User = Depends(require_permission("exec:run")),
    db: AsyncSession = Depends(get_db),
):
    job = await _owned_job(db, job_id, current)
    if job.workflow_mode == "staged" or job.status not in {"review_required", "published"}:
        raise ConflictError("请先完成用例审核和发布")
    case_ids = list((await db.execute(select(AITestCaseDraft.published_case_id).where(
        AITestCaseDraft.job_id == job_id, AITestCaseDraft.published_case_id.is_not(None)
    ).order_by(AITestCaseDraft.id))).scalars().all())
    return await _queue_workshop_execution(job, case_ids, current, db, mode="run")


@router.post("/jobs/{job_id}/precheck")
async def run_workshop_precheck(
    job_id: int,
    current: User = Depends(require_permission("case:manage")),
    _: User = Depends(require_permission("exec:run")),
    db: AsyncSession = Depends(get_db),
):
    job = await _owned_job(db, job_id, current)
    if job.workflow_mode == "staged" or job.status not in {"review_required", "published"}:
        raise ConflictError("请先完成用例审核和发布")
    roles = list((await db.execute(select(AITestCredential.id).where(
        AITestCredential.job_id == job_id))).scalars().all())
    if not roles:
        raise ConflictError("当前任务没有测试角色")
    drafts = list((await db.execute(select(AITestCaseDraft).where(
        AITestCaseDraft.job_id == job_id, AITestCaseDraft.case_type == "ui",
        AITestCaseDraft.published_case_id.is_not(None),
    ).order_by(AITestCaseDraft.id))).scalars().all())
    case_ids = []
    for draft in drafts:
        if not draft.role_label:
            continue
        try:
            steps = json.loads(draft.payload_json).get("ui_steps", [])
            if isinstance(steps, str):
                steps = json.loads(steps)
        except (TypeError, ValueError):
            continue
        if has_login_placeholder(steps):
            case_ids.append(draft.published_case_id)
    return await _queue_workshop_execution(job, case_ids, current, db, mode="precheck")


@router.post("/jobs/{job_id}/run-smoke")
async def run_smoke(
    job_id: int,
    current: User = Depends(require_permission("case:manage")),
    _: User = Depends(require_permission("exec:run")),
    _suite: User = Depends(require_permission("suite:manage")),
    db: AsyncSession = Depends(get_db),
):
    job = await _owned_job(db, job_id, current)
    if job.workflow_mode != "staged" or job.phase != "smoke":
        raise ConflictError("该任务没有待执行的冒烟用例")
    if job.status == "smoke_running" and job.smoke_record_id:
        return {"code": 200, "message": "冒烟测试正在执行", "data": {"record_id": job.smoke_record_id}}
    if job.status not in {"smoke_ready", "smoke_failed"}:
        raise ConflictError("请先审核并发布冒烟用例")
    drafts = list((await db.execute(select(AITestCaseDraft).where(
        AITestCaseDraft.job_id == job_id,
        AITestCaseDraft.phase == "smoke",
        AITestCaseDraft.published_case_id.is_not(None),
    ).order_by(AITestCaseDraft.id))).scalars().all())
    if not drafts:
        raise ConflictError("没有已发布的冒烟用例")
    if await db.scalar(select(AITestCredential.id).where(AITestCredential.job_id == job_id)) is not None:
        if not any(draft.case_type == "ui" for draft in drafts):
            raise ConflictError("带测试账号的任务至少需要一条已发布的 UI 登录用例")
    ids = [draft.published_case_id for draft in drafts]
    plan = await build_plan(db, case_ids=ids)
    record = await create_record(db, plan, name=f"AI 冒烟：{job.name}", triggered_by="ai-smoke", status="queued")
    await exec_queue.enqueue(
        db, record, plan_args={"case_ids": ids, "suite_id": None, "env_id": None},
        workers=1, user_id=current.id,
    )
    job.smoke_record_id = record.id
    job.status = "smoke_running"
    job.stage = "smoke_running"
    await db.commit()
    if not exec_queue.queue_enabled():
        asyncio.create_task(exec_queue.run_detached(record.id))
    return {"code": 200, "message": "已进入冒烟测试队列", "data": {"record_id": record.id, "status": record.status}}


@router.post("/jobs/{job_id}/continue")
async def continue_after_smoke(
    job_id: int,
    current: User = Depends(require_permission("case:manage")),
    db: AsyncSession = Depends(get_db),
):
    job = await _owned_job(db, job_id, current)
    if job.workflow_mode != "staged":
        raise ConflictError("该任务不是分阶段任务")
    if job.phase == "remaining" and job.status in {"queued", "processing", "review_required", "published"}:
        return {"code": 200, "message": "已继续生成", "data": job_to_dict(job)}
    if job.phase != "smoke" or job.status != "smoke_failed":
        raise ConflictError("只有冒烟未通过时才需要确认继续生成")
    if job.coverage == "smoke":
        job.status = job.stage = "published"
    else:
        job.phase = "remaining"
        job.status = job.stage = "queued"
        job.progress = 0
        job.completed_at = None
    job.error = None
    await db.commit()
    return {"code": 200, "message": "已按确认继续生成", "data": job_to_dict(job)}
