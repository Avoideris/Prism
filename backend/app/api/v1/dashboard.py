"""仪表盘统计 API 路由：聚合平台核心指标。"""
import json

from fastapi import APIRouter, Depends
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.v1.auth import get_current_user_dep
from app.core.pagination import RecentLimit, recent_limit
from app.database import get_db
from app.models.execution import ExecutionRecord, PerfResult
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
    limit: RecentLimit = 8,
    _: User = Depends(get_current_user_dep),
    db: AsyncSession = Depends(get_db),
):
    """最近执行记录。

    `limit` 走上限收口（`core/pagination.RecentLimit`）：这里**只做卡片展示**，
    没有"翻到第 2 页"的语义，所以不套 `PageOut`；但也不能像原先那样无上限 ——
    `?limit=999999999` 会把整张执行表读进内存再序列化。
    """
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

    **按本地日历天分桶**，不用 `func.date(created_at)`：库里存的是 UTC，
    而用户看的是本地日期。SQL 里按 UTC 取日期部分，会把凌晨 0~8 点（中国区）
    的执行算到**前一天**的柱子上——夜里跑的批次第二天在趋势图上凭空消失。
    时区换算交给 Python（DB 侧的 `CONVERT_TZ` / `datetime(...,'+8 hours')` 两种库写法不同，
    不可移植），窗口最多 days 天、只取两列，量级可忽略。
    某天无执行记录则补 0 占位，前端折线不断点。
    """
    import datetime as _dt

    today = _dt.datetime.now().astimezone()  # 带本机时区的"现在"
    tz = today.tzinfo
    start_local = _dt.datetime.combine(
        today.date() - _dt.timedelta(days=days - 1), _dt.time.min, tzinfo=tz
    )
    rows = await db.execute(
        select(ExecutionRecord.created_at, ExecutionRecord.status).where(
            ExecutionRecord.created_at >= start_local.astimezone(_dt.timezone.utc)
        )
    )
    by_date: dict[str, dict] = {}
    for created_at, status in rows.all():
        if created_at is None:
            continue
        key = created_at.astimezone(tz).date().isoformat()
        item = by_date.setdefault(key, {"exec_count": 0, "passed": 0})
        item["exec_count"] += 1
        if status == "passed":
            item["passed"] += 1

    # 补齐缺失天 0，并算通过率
    series = []
    for i in range(days):
        day = today.date() - _dt.timedelta(days=days - 1 - i)
        item = by_date.get(day.isoformat(), {"exec_count": 0, "passed": 0})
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


@router.get("/perf-summary")
async def perf_summary(
    limit: recent_limit(20) = 5,
    _: User = Depends(get_current_user_dep),
    db: AsyncSession = Depends(get_db),
):
    """性能压测摘要：最近几条终态压测的关键指标（PRD DB-05）。

    只取终态行（done/failed/stopped）：running 的行 metrics 还是空的，放进来只会
    显示一排 0。展示口径以 metrics JSON 为准（反规范化的整数列会被截断，§3.15）。

    `limit` 走上限收口。**`recent_limit(20)` 是显式保留的原有口径**：原先这里手写
    ``limit = max(1, min(limit, 20))``，是"上限"这件事在本仓的**第三份实现**
    （另两份是 `PageParams.__post_init__` 的夹取与 `notifications` 的 `Query(le=100)`）。
    收口后行为逐字不变（默认 5、上限 20），只是这一处不再自己夹。
    """
    rows = await db.execute(
        select(PerfResult)
        .where(PerfResult.status != "running")
        .order_by(PerfResult.id.desc())
        .limit(limit)
    )
    out = []
    for r in rows.scalars().all():
        try:
            m = json.loads(r.metrics) if r.metrics else {}
        except Exception:  # noqa: BLE001
            m = {}
        out.append(
            {
                "id": r.id,
                "plan_id": r.plan_id,
                "group_id": r.group_id,
                "status": r.status,
                "tps": m.get("tps", r.tps),
                "avg_rt_ms": m.get("avg_rt_ms", r.avg_rt_ms),
                "p95_ms": m.get("p95_ms"),
                "error_rate": float(r.error_rate),
                "concurrency": m.get("concurrency"),
                "engine": m.get("engine"),
                "sla_violations": m.get("sla_violations"),
                "created_at": r.created_at.isoformat() if r.created_at else None,
            }
        )
    return {"code": 200, "message": "success", "data": out}
