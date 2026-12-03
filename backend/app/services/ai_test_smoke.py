"""Advance staged workshop jobs when their persisted smoke record finishes."""

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.ai_testing import AITestJob
from app.models.execution import ExecutionRecord
from app.models.ai_testing import AITestCaseDraft
from app.models.testdesign import Suite, SuiteItem, TestCase


def suite_name_for_module(module_name: str | None) -> str:
    module = (module_name or "通用").strip().replace("\r", " ").replace("\n", " ") or "通用"
    return f"冒烟测试--{module[:128]}"


async def _attach_passing_cases(db: AsyncSession, job: AITestJob) -> None:
    drafts = list((await db.execute(select(AITestCaseDraft).where(
        AITestCaseDraft.job_id == job.id,
        AITestCaseDraft.phase == "smoke",
        AITestCaseDraft.published_case_id.is_not(None),
    ).order_by(AITestCaseDraft.id))).scalars().all())
    case_ids = {draft.published_case_id for draft in drafts}
    if not case_ids:
        return
    cases = list((await db.execute(select(TestCase).where(TestCase.id.in_(case_ids)))).scalars().all())
    if len(cases) != len(case_ids) or any(case.project_id != job.project_id for case in cases):
        raise RuntimeError("冒烟用例不存在或不属于当前项目，未创建套件")
    groups: dict[str, list[int]] = {}
    for draft in drafts:
        ids = groups.setdefault(suite_name_for_module(draft.module_name), [])
        if draft.published_case_id not in ids:
            ids.append(draft.published_case_id)

    for name, ids in groups.items():
        suite = await db.scalar(select(Suite).where(Suite.project_id == job.project_id, Suite.name == name).order_by(Suite.id))
        if suite is None:
            suite = Suite(project_id=job.project_id, name=name, on_failure="stop")
            db.add(suite)
            await db.flush()
        else:
            suite.on_failure = "stop"
        items = list((await db.execute(select(SuiteItem).where(SuiteItem.suite_id == suite.id))).scalars().all())
        existing = {item.case_id for item in items}
        next_order = max((item.order_no for item in items), default=-1) + 1
        for case_id in ids:
            if case_id not in existing:
                db.add(SuiteItem(suite_id=suite.id, case_id=case_id, order_no=next_order, enabled=1))
                existing.add(case_id)
                next_order += 1


async def sync_smoke_records(db: AsyncSession) -> int:
    rows = await db.execute(
        select(AITestJob, ExecutionRecord)
        .join(ExecutionRecord, AITestJob.smoke_record_id == ExecutionRecord.id)
        .where(AITestJob.status == "smoke_running", ExecutionRecord.status.in_(("passed", "failed", "error")))
    )
    count = 0
    for job, record in rows.all():
        success = (record.status == "passed" and record.total > 0
                   and record.passed == record.total and record.failed == 0 and record.skipped == 0)
        if success:
            await _attach_passing_cases(db, job)
            if job.coverage == "smoke":
                job.status = job.stage = "published"
            else:
                job.phase = "remaining"
                job.status = job.stage = "queued"
                job.progress = 0
                job.completed_at = None
            job.error = None
        else:
            job.status = job.stage = "smoke_failed"
            job.error = "冒烟测试未全部通过；请查看执行记录并决定是否继续生成"
        count += 1
    if count:
        await db.commit()
    return count
