"""Requirement coverage, exact duplicate hints and user feedback for AI cases."""
import json
import re
from collections import Counter, defaultdict
from typing import Literal
from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from app.api.v1.auth import require_permission
from app.database import get_db
from app.models.ai_case_feedback import AiCaseFeedback
from app.models.ai_case_traceability import AiCaseRequirement
from app.models.execution import ExecutionRecord
from app.models.project import Project
from app.models.system import User
from app.models.testdesign import TestCase

router = APIRouter(prefix="/ai-case-generator/traceability")


class CaseFeedbackIn(BaseModel):
    project_id: int
    verdict: Literal["accepted", "needs_revision", "duplicate"]
    covered_acceptance: list[str] = Field(default_factory=list, max_length=40)
    note: str = Field(default="", max_length=2000)
    duplicate_of_case_id: int | None = None


def find_exact_duplicate_groups(cases):
    """Only flag exact same-name/type/steps pairs; avoid fuzzy false positives."""
    buckets = defaultdict(list)
    for case in cases:
        title = re.sub(r"\s+", " ", (case.name or "").strip()).casefold()
        step_field = "api_steps" if case.case_type == "api" else "ui_steps"
        raw_steps = getattr(case, step_field, None)
        try:
            steps = json.loads(raw_steps) if isinstance(raw_steps, str) else raw_steps
        except (TypeError, ValueError):
            continue
        if not title or not isinstance(steps, list) or not steps:
            continue
        signature = json.dumps(steps, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
        buckets[(case.case_type, title, signature)].append(case)
    groups = []
    for rows in buckets.values():
        if len(rows) > 1:
            groups.append({"case_ids": [row.id for row in rows], "case_names": [row.name for row in rows]})
    return groups


def validate_feedback_coverage(acceptance, verdict, covered):
    values = list(dict.fromkeys(value.strip() for value in covered if isinstance(value, str) and value.strip()))
    if any(value not in acceptance for value in values):
        raise ValueError("覆盖项必须来自该需求的验收条件")
    if verdict != "accepted" and values:
        raise ValueError("仅确认有效的用例可标记验收覆盖项")
    return values


def _accepted_coverage(feedback_rows):
    covered = defaultdict(set)
    for row in feedback_rows:
        if row.verdict != "accepted":
            continue
        try:
            values = json.loads(row.covered_acceptance_json or "[]")
        except (TypeError, ValueError):
            continue
        covered[row.case_id].update(value for value in values if isinstance(value, str))
    return covered


def build_traceability_payload(requirements, cases, runs, unlinked_cases=(), feedback=(),
                               current_user_id=None, duplicate_candidates=None):
    latest = {}
    for row in runs:
        latest.setdefault(row.target_id, row)
    feedback_by_case = defaultdict(list)
    for row in feedback:
        feedback_by_case[row.case_id].append(row)
    confirmed = _accepted_coverage(feedback)
    by_req = defaultdict(list)
    for case in cases:
        run = latest.get(case.id)
        case_feedback = feedback_by_case[case.id]
        counts = Counter(row.verdict for row in case_feedback)
        mine = next((row for row in case_feedback if row.user_id == current_user_id), None)
        by_req[case.ai_requirement_id].append({
            "id": case.id, "name": case.name, "case_type": case.case_type,
            "source_ref": case.source_ref,
            "latest_run": ({"id": run.id, "status": run.status, "created_at": run.created_at.isoformat(),
                            "total": run.total, "passed": run.passed, "failed": run.failed}
                           if run else None),
            "feedback_summary": {"total": len(case_feedback), "accepted": counts["accepted"],
                                 "needs_revision": counts["needs_revision"], "duplicate": counts["duplicate"]},
            "my_feedback": ({"verdict": mine.verdict,
                             "covered_acceptance": json.loads(mine.covered_acceptance_json or "[]"),
                             "note": mine.note or "", "duplicate_of_case_id": mine.duplicate_of_case_id}
                            if mine else None),
        })
    payload = []
    for req in requirements:
        acceptance = json.loads(req.acceptance_json)
        req_cases = by_req.get(req.id, [])
        coverage = []
        for criterion in acceptance:
            count = sum(criterion in confirmed.get(case.id, set()) for case in cases
                        if case.ai_requirement_id == req.id)
            coverage.append({"text": criterion, "confirmed_case_count": count, "confirmed": count > 0})
        payload.append({"id": req.id, "key": req.requirement_key, "module": req.module,
                        "title": req.title, "description": req.description,
                        "acceptance": acceptance, "acceptance_coverage": coverage,
                        "evidence": req.evidence, "cases": req_cases})
    return payload


@router.get("")
async def get_traceability(project_id: int = Query(...),
                           user: User = Depends(require_permission("case:manage")),
                           db: AsyncSession = Depends(get_db)):
    if await db.get(Project, project_id) is None:
        raise HTTPException(404, "项目不存在")
    requirements = list((await db.execute(select(AiCaseRequirement)
        .where(AiCaseRequirement.project_id == project_id)
        .order_by(AiCaseRequirement.module, AiCaseRequirement.id))).scalars())
    req_ids = [r.id for r in requirements]
    cases = list((await db.execute(select(TestCase).where(TestCase.ai_requirement_id.in_(req_ids))
        .order_by(TestCase.id))).scalars()) if req_ids else []
    case_ids = [c.id for c in cases]
    runs = list((await db.execute(select(ExecutionRecord)
        .where(ExecutionRecord.target_type == "case", ExecutionRecord.target_id.in_(case_ids))
        .order_by(ExecutionRecord.created_at.desc(), ExecutionRecord.id.desc()))).scalars()) if case_ids else []
    feedback = list((await db.execute(select(AiCaseFeedback).where(AiCaseFeedback.case_id.in_(case_ids)))).scalars()) if case_ids else []
    unlinked = list((await db.execute(select(TestCase).where(
        TestCase.project_id == project_id, TestCase.source == "ai", TestCase.ai_requirement_id.is_(None)
    ).order_by(TestCase.id.desc()).limit(200))).scalars())
    ai_cases = list((await db.execute(select(TestCase).where(
        TestCase.project_id == project_id, TestCase.source == "ai").order_by(TestCase.id))).scalars())
    payload = build_traceability_payload(requirements, cases, runs, unlinked, feedback, user.id, ai_cases)
    return {"project_id": project_id, "requirements": payload,
            "unlinked_cases": [{"id": c.id, "name": c.name, "case_type": c.case_type,
                                "source_ref": c.source_ref} for c in unlinked],
            "possible_duplicates": find_exact_duplicate_groups(ai_cases)}


@router.put("/cases/{case_id}/feedback")
async def save_case_feedback(case_id: int, data: CaseFeedbackIn,
                             user: User = Depends(require_permission("case:manage")),
                             db: AsyncSession = Depends(get_db)):
    case = await db.scalar(select(TestCase).where(
        TestCase.id == case_id, TestCase.project_id == data.project_id,
        TestCase.source == "ai", TestCase.ai_requirement_id.is_not(None)))
    if case is None:
        raise HTTPException(404, "仅支持反馈已关联的 AI 用例")
    requirement = await db.get(AiCaseRequirement, case.ai_requirement_id)
    if requirement is None or requirement.project_id != data.project_id:
        raise HTTPException(404, "需求追溯记录不存在")
    acceptance = json.loads(requirement.acceptance_json)
    try:
        covered = validate_feedback_coverage(acceptance, data.verdict, data.covered_acceptance)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    duplicate_of = data.duplicate_of_case_id
    if duplicate_of is not None:
        if data.verdict != "duplicate" or duplicate_of == case_id:
            raise HTTPException(422, "重复用例关联无效")
        target = await db.scalar(select(TestCase).where(
            TestCase.id == duplicate_of, TestCase.project_id == data.project_id))
        if target is None:
            raise HTTPException(422, "重复目标必须属于同一项目")
    row = await db.scalar(select(AiCaseFeedback).where(
        AiCaseFeedback.case_id == case_id, AiCaseFeedback.user_id == user.id))
    if row is None:
        row = AiCaseFeedback(case_id=case_id, project_id=data.project_id, user_id=user.id,
                             verdict=data.verdict)
        db.add(row)
    row.verdict = data.verdict
    row.covered_acceptance_json = json.dumps(covered, ensure_ascii=False)
    row.note = data.note.strip()
    row.duplicate_of_case_id = duplicate_of
    await db.flush()
    return {"case_id": case_id, "verdict": row.verdict,
            "covered_acceptance": covered, "duplicate_of_case_id": row.duplicate_of_case_id}
