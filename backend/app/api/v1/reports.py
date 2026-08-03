"""测试报告 API：基于执行记录生成报告摘要 + 查询。

MVP 生成 JSON 摘要报告（含通过率、耗时分布、失败用例明细）。
Allure 集成需在执行时产出 allure-results 目录，可在此基础上扩展 report_path。
"""
import json

from fastapi import APIRouter, Depends
from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.v1.auth import get_current_user_dep
from app.core.exceptions import NotFoundError
from app.database import get_db
from app.models.execution import ExecutionRecord, TestReport
from app.models.system import User
from app.services.allure import build_allure_report

router = APIRouter(prefix="/reports", tags=["报告管理"])


class GenerateIn(BaseModel):
    record_id: int
    report_type: str = "json"  # json / allure


def _build_summary(record: ExecutionRecord) -> dict:
    """从执行记录构建报告摘要。"""
    try:
        results = json.loads(record.logs) if record.logs else []
    except Exception:  # noqa: BLE001
        results = []

    durations = [r.get("duration_ms", 0) for r in results if isinstance(r, dict)]
    failed_cases = [
        {
            "case_id": r.get("case_id"),
            "name": r.get("name"),
            "status": r.get("status"),
            "error": r.get("error"),
        }
        for r in results
        if isinstance(r, dict) and r.get("status") != "passed"
    ]

    pass_rate = round(record.passed / record.total * 100, 2) if record.total else 0.0
    return {
        "record_id": record.id,
        "name": record.name,
        "status": record.status,
        "total": record.total,
        "passed": record.passed,
        "failed": record.failed,
        "pass_rate": pass_rate,
        "duration_ms": record.duration_ms,
        "avg_case_ms": round(sum(durations) / len(durations), 2) if durations else 0,
        "max_case_ms": max(durations) if durations else 0,
        "failed_cases": failed_cases,
        "triggered_by": record.triggered_by,
    }


@router.get("")
async def list_reports(
    limit: int = 50,
    _: User = Depends(get_current_user_dep),
    db: AsyncSession = Depends(get_db),
):
    """报告列表。"""
    result = await db.execute(
        select(TestReport).order_by(TestReport.id.desc()).limit(limit)
    )
    reports = result.scalars().all()

    out = []
    for r in reports:
        try:
            summary = json.loads(r.summary) if r.summary else {}
        except Exception:  # noqa: BLE001
            summary = {}
        out.append(
            {
                "id": r.id,
                "record_id": r.record_id,
                "report_type": r.report_type,
                "report_path": r.report_path,
                "name": summary.get("name"),
                "status": summary.get("status"),
                "total": summary.get("total", 0),
                "passed": summary.get("passed", 0),
                "failed": summary.get("failed", 0),
                "pass_rate": summary.get("pass_rate", 0),
                "duration_ms": summary.get("duration_ms", 0),
                "created_at": r.created_at.isoformat() if r.created_at else None,
            }
        )
    return {"code": 200, "message": "success", "data": out}


@router.post("/generate")
async def generate_report(
    payload: GenerateIn,
    _: User = Depends(get_current_user_dep),
    db: AsyncSession = Depends(get_db),
):
    """为指定执行记录生成报告。"""
    record = await db.get(ExecutionRecord, payload.record_id)
    if not record:
        raise NotFoundError("执行记录不存在")

    summary = _build_summary(record)
    report = TestReport(
        record_id=record.id,
        report_type=payload.report_type,
        report_path=None,
        summary=json.dumps(summary, ensure_ascii=False),
    )
    db.add(report)
    await db.flush()
    await db.refresh(report)

    return {
        "code": 200,
        "message": "报告已生成",
        "data": {"id": report.id, "summary": summary},
    }


@router.get("/{report_id}")
async def get_report(
    report_id: int,
    _: User = Depends(get_current_user_dep),
    db: AsyncSession = Depends(get_db),
):
    """报告详情。"""
    r = await db.get(TestReport, report_id)
    if not r:
        raise NotFoundError("报告不存在")
    try:
        summary = json.loads(r.summary) if r.summary else {}
    except Exception:  # noqa: BLE001
        summary = {}
    return {
        "code": 200,
        "message": "success",
        "data": {
            "id": r.id,
            "record_id": r.record_id,
            "report_type": r.report_type,
            "report_path": r.report_path,
            "summary": summary,
            "created_at": r.created_at.isoformat() if r.created_at else None,
        },
    }


@router.delete("/{report_id}")
async def delete_report(
    report_id: int,
    _: User = Depends(get_current_user_dep),
    db: AsyncSession = Depends(get_db),
):
    """删除报告。"""
    r = await db.get(TestReport, report_id)
    if not r:
        raise NotFoundError("报告不存在")
    await db.delete(r)
    return {"code": 200, "message": "已删除", "data": {"id": report_id}}


@router.post("/allure")
async def generate_allure(
    payload: GenerateIn,
    _: User = Depends(get_current_user_dep),
    db: AsyncSession = Depends(get_db),
):
    """为执行记录生成 Allure 报告。

    产出标准 allure-results JSON；若本机装有 allure CLI + Java 则进一步生成
    HTML 报告并返回可访问路径，否则优雅降级（仅返回 results 目录 + 摘要）。
    """
    record = await db.get(ExecutionRecord, payload.record_id)
    if not record:
        raise NotFoundError("执行记录不存在")

    try:
        results = json.loads(record.logs) if record.logs else []
    except Exception:  # noqa: BLE001
        results = []

    summary = _build_summary(record)
    allure_info = build_allure_report(record_id=record.id, name=record.name, results=results)

    report = TestReport(
        record_id=record.id,
        report_type="allure",
        report_path=allure_info.get("html_url") or allure_info.get("results_dir"),
        summary=json.dumps(summary, ensure_ascii=False),
    )
    db.add(report)
    await db.flush()
    await db.refresh(report)

    return {
        "code": 200,
        "message": "Allure 报告已生成" if allure_info.get("html_generated") else "Allure 结果已生成（未安装 allure CLI/Java，仅产出 results）",
        "data": {
            "id": report.id,
            "summary": summary,
            "allure": allure_info,
        },
    }
