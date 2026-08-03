"""仪表盘统计 API 路由：聚合平台核心指标。"""
from fastapi import APIRouter, Depends
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.v1.auth import get_current_user_dep
from app.database import get_db
from app.models.execution import ExecutionRecord
from app.models.project import Project
from app.models.system import User
from app.models.testdesign import TestCase

router = APIRouter(prefix="/dashboard", tags=["数据总览"])


@router.get("/stats")
async def get_stats(
    _: User = Depends(get_current_user_dep), db: AsyncSession = Depends(get_db)
):
    """核心指标卡数据。"""
    project_total = await db.scalar(select(func.count(Project.id))) or 0
    case_total = await db.scalar(select(func.count(TestCase.id))) or 0
    exec_total = await db.scalar(select(func.count(ExecutionRecord.id))) or 0
    passed = await db.scalar(
        select(func.count(ExecutionRecord.id)).where(ExecutionRecord.status == "passed")
    ) or 0
    pass_rate = round(passed / exec_total * 100, 1) if exec_total else 0.0

    return {
        "code": 200,
        "message": "success",
        "data": {
            "project_total": project_total,
            "case_total": case_total,
            "exec_total": exec_total,
            "pass_rate": pass_rate,
        },
    }


@router.get("/recent-executions")
async def recent_executions(
    limit: int = 8,
    _: User = Depends(get_current_user_dep),
    db: AsyncSession = Depends(get_db),
):
    """最近执行记录。"""
    result = await db.execute(
        select(ExecutionRecord).order_by(ExecutionRecord.id.desc()).limit(limit)
    )
    records = result.scalars().all()
    return {
        "code": 200,
        "message": "success",
        "data": [
            {
                "id": r.id,
                "name": r.name,
                "target_type": r.target_type,
                "status": r.status,
                "total": r.total,
                "passed": r.passed,
                "failed": r.failed,
                "duration_ms": r.duration_ms,
                "triggered_by": r.triggered_by,
            }
            for r in records
        ],
    }


@router.get("/trend")
async def exec_trend(
    days: int = 7,
    _: User = Depends(get_current_user_dep),
    db: AsyncSession = Depends(get_db),
):
    """执行趋势：按天聚合最近 days 天的执行量与通过率（通过/已执行*100）。

    SQLite/MySQL 通用：用 func.date(created_at) 取日期部分 group。
    某天无执行记录则补 0 占位，前端折线不断点。
    """
    import datetime as _dt

    today = _dt.date.today()
    # 按天 group：取 date(created_at)
    day_expr = func.date(ExecutionRecord.created_at).label("d")
    rows = await db.execute(
        select(day_expr, func.count(ExecutionRecord.id))
        .where(ExecutionRecord.created_at >= today - _dt.timedelta(days=days - 1))
        .group_by(day_expr)
        .order_by(day_expr)
    )
    by_date: dict[str, dict] = {}
    for d, cnt in rows.all():
        key = str(d)
        by_date[key] = {"date": key, "exec_count": int(cnt or 0), "passed": 0}
    # 取每天通过数
    passed_rows = await db.execute(
        select(
            day_expr,
            func.count(ExecutionRecord.id),
        )
        .where(
            ExecutionRecord.created_at >= today - _dt.timedelta(days=days - 1),
            ExecutionRecord.status == "passed",
        )
        .group_by(day_expr)
    )
    for d, cnt in passed_rows.all():
        by_date[str(d)]["passed"] = int(cnt or 0)

    # 补齐缺失天 0，并算通过率
    series = []
    for i in range(days):
        day = today - _dt.timedelta(days=days - 1 - i)
        key = day.isoformat()
        item = by_date.get(
            key, {"date": key, "exec_count": 0, "passed": 0}
        )
        ec = item["exec_count"]
        pr = round(item["passed"] / ec * 100, 1) if ec else 0.0
        series.append(
            {
                "date": f"{day.month:02d}-{day.day:02d}",
                "执行量": ec,
                "通过率": pr,
            }
        )
    return {"code": 200, "message": "success", "data": series}
