"""性能测试 API：计划/线程组 CRUD + 并发压测执行。

MVP 采用 httpx + 线程池实现真实并发压测，产出 TPS / 响应时间 / 错误率等指标。
生产可替换为 Locust 分布式 master/worker（模型已预留 apis / users / spawn_rate 字段）。
"""
import json
import statistics
import time

import httpx
from fastapi import APIRouter, Depends
from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from starlette.concurrency import run_in_threadpool

from app.api.v1.auth import get_current_user_dep
from app.core.exceptions import NotFoundError
from app.database import get_db
from app.models.execution import PerfPlan, PerfResult, PerfThreadGroup
from app.models.project import Environment
from app.models.system import User
from app.models.testdesign import Api
from app.services import locust_runner
from app.services.perf_metrics import collect_cpu

router = APIRouter(prefix="/perf", tags=["性能测试"])


# ==================== 计划 ====================
class PlanIn(BaseModel):
    project_id: int
    name: str
    description: str | None = None
    # 被测端 CPU 指标采集端点（可选），由数字网关返回 {"cpu": 0~100}
    metrics_url: str | None = None


@router.get("/plans")
async def list_plans(
    project_id: int | None = None,
    _: User = Depends(get_current_user_dep),
    db: AsyncSession = Depends(get_db),
):
    """性能计划列表（含线程组数）。"""
    stmt = select(PerfPlan)
    if project_id is not None:
        stmt = stmt.where(PerfPlan.project_id == project_id)
    result = await db.execute(stmt.order_by(PerfPlan.id.desc()))
    plans = result.scalars().all()

    out = []
    for p in plans:
        rows = await db.execute(
            select(PerfThreadGroup).where(PerfThreadGroup.plan_id == p.id)
        )
        groups = rows.scalars().all()
        out.append(
            {
                "id": p.id,
                "project_id": p.project_id,
                "name": p.name,
                "description": p.description,
                "metrics_url": p.metrics_url,
                "group_count": len(groups),
                "created_at": p.created_at.isoformat() if p.created_at else None,
            }
        )
    return {"code": 200, "message": "success", "data": out}


@router.post("/plans")
async def create_plan(
    data: PlanIn,
    _: User = Depends(get_current_user_dep),
    db: AsyncSession = Depends(get_db),
):
    """新建性能计划。"""
    p = PerfPlan(**data.model_dump())
    db.add(p)
    await db.flush()
    await db.refresh(p)
    return {"code": 200, "message": "已创建", "data": {"id": p.id, "name": p.name}}


@router.delete("/plans/{plan_id}")
async def delete_plan(
    plan_id: int,
    _: User = Depends(get_current_user_dep),
    db: AsyncSession = Depends(get_db),
):
    """删除计划（级联线程组）。"""
    p = await db.get(PerfPlan, plan_id)
    if not p:
        raise NotFoundError("计划不存在")
    await db.delete(p)
    return {"code": 200, "message": "已删除", "data": {"id": plan_id}}


class PlanMetricsUpdate(BaseModel):
    """更新性能计划的指标采集端点。"""
    metrics_url: str | None = None


@router.patch("/plans/{plan_id}/metrics")
async def update_plan_metrics(
    plan_id: int,
    data: PlanMetricsUpdate,
    _: User = Depends(get_current_user_dep),
    db: AsyncSession = Depends(get_db),
):
    """设置被测端 CPU 指标采集端点（留空则停用 CPU 采集）。"""
    p = await db.get(PerfPlan, plan_id)
    if not p:
        raise NotFoundError("计划不存在")
    p.metrics_url = (data.metrics_url or None)
    await db.flush()
    return {"code": 200, "message": "已更新", "data": {"id": plan_id, "metrics_url": p.metrics_url}}


# ==================== 线程组 ====================
class GroupIn(BaseModel):
    name: str
    users: int = 10
    spawn_rate: int = 1
    duration_sec: int = 10
    api_ids: list[int] = []


@router.get("/plans/{plan_id}/groups")
async def list_groups(
    plan_id: int,
    _: User = Depends(get_current_user_dep),
    db: AsyncSession = Depends(get_db),
):
    """线程组列表。"""
    rows = await db.execute(
        select(PerfThreadGroup).where(PerfThreadGroup.plan_id == plan_id)
    )
    out = []
    for g in rows.scalars().all():
        try:
            api_ids = json.loads(g.apis) if g.apis else []
        except Exception:  # noqa: BLE001
            api_ids = []
        out.append(
            {
                "id": g.id,
                "plan_id": g.plan_id,
                "name": g.name,
                "users": g.users,
                "spawn_rate": g.spawn_rate,
                "duration_sec": g.duration_sec,
                "api_ids": api_ids,
            }
        )
    return {"code": 200, "message": "success", "data": out}


@router.post("/plans/{plan_id}/groups")
async def create_group(
    plan_id: int,
    data: GroupIn,
    _: User = Depends(get_current_user_dep),
    db: AsyncSession = Depends(get_db),
):
    """新增线程组（引用接口管理的接口）。"""
    p = await db.get(PerfPlan, plan_id)
    if not p:
        raise NotFoundError("计划不存在")
    g = PerfThreadGroup(
        plan_id=plan_id,
        name=data.name,
        users=data.users,
        spawn_rate=data.spawn_rate,
        duration_sec=data.duration_sec,
        apis=json.dumps(data.api_ids),
    )
    db.add(g)
    await db.flush()
    await db.refresh(g)
    return {"code": 200, "message": "已创建", "data": {"id": g.id}}


@router.delete("/groups/{group_id}")
async def delete_group(
    group_id: int,
    _: User = Depends(get_current_user_dep),
    db: AsyncSession = Depends(get_db),
):
    """删除线程组。"""
    g = await db.get(PerfThreadGroup, group_id)
    if not g:
        raise NotFoundError("线程组不存在")
    await db.delete(g)
    return {"code": 200, "message": "已删除", "data": {"id": group_id}}


# ==================== 压测执行 ====================
def _run_load(targets: list[dict], users: int, duration_sec: int) -> dict:
    """并发压测（同步，放线程池执行）。

    :param targets: [{method, url}]
    :param users: 并发数
    :param duration_sec: 持续秒数
    """
    import concurrent.futures

    latencies: list[float] = []
    errors = 0
    total = 0
    deadline = time.time() + duration_sec

    def worker() -> None:
        nonlocal errors, total
        with httpx.Client(timeout=10) as client:
            idx = 0
            while time.time() < deadline:
                t = targets[idx % len(targets)]
                idx += 1
                started = time.time()
                try:
                    resp = client.request(t["method"], t["url"])
                    cost = (time.time() - started) * 1000
                    latencies.append(cost)
                    total += 1
                    if resp.status_code >= 400:
                        errors += 1
                except Exception:  # noqa: BLE001
                    latencies.append((time.time() - started) * 1000)
                    total += 1
                    errors += 1

    started_at = time.time()
    with concurrent.futures.ThreadPoolExecutor(max_workers=users) as pool:
        futures = [pool.submit(worker) for _ in range(users)]
        concurrent.futures.wait(futures)
    elapsed = max(time.time() - started_at, 0.001)

    if not latencies:
        return {
            "total": 0,
            "tps": 0,
            "avg_rt_ms": 0,
            "p95_ms": 0,
            "error_rate": 0,
            "concurrency": users,
            "trans_per_sec": 0,
            "cpu_used": None,
            "engine": "httpx",
        }

    sorted_lat = sorted(latencies)
    p95_idx = int(len(sorted_lat) * 0.95) - 1
    return {
        "total": total,
        "tps": round(total / elapsed, 2),  # 事务处理速度
        "avg_rt_ms": round(statistics.mean(latencies), 2),
        "p95_ms": round(sorted_lat[max(p95_idx, 0)], 2),
        "min_ms": round(min(latencies), 2),
        "max_ms": round(max(latencies), 2),
        "errors": errors,
        "error_rate": round(errors / total * 100, 2) if total else 0,
        "concurrency": users,  # 并发量
        "trans_per_sec": round(total / elapsed, 2),
        "elapsed_sec": round(elapsed, 2),
        # 被测服务器 CPU 需在被测端采集（node_exporter 等），平台自身无法测，不造假。
        "cpu_used": None,
        "engine": "httpx",
    }


class RunPerfIn(BaseModel):
    group_id: int
    env_id: int | None = None


@router.post("/run")
async def run_perf(
    payload: RunPerfIn,
    _: User = Depends(get_current_user_dep),
    db: AsyncSession = Depends(get_db),
):
    """执行压测并保存结果。"""
    g = await db.get(PerfThreadGroup, payload.group_id)
    if not g:
        raise NotFoundError("线程组不存在")

    try:
        api_ids = json.loads(g.apis) if g.apis else []
    except Exception:  # noqa: BLE001
        api_ids = []
    if not api_ids:
        raise NotFoundError("线程组未配置接口")

    rows = await db.execute(select(Api).where(Api.id.in_(api_ids)))
    apis = rows.scalars().all()
    if not apis:
        raise NotFoundError("引用的接口不存在")

    base_url = ""
    if payload.env_id:
        env = await db.get(Environment, payload.env_id)
        if env:
            base_url = env.base_url.rstrip("/")

    targets = []
    for a in apis:
        url = a.path if a.path.startswith("http") else base_url + "/" + a.path.lstrip("/")
        targets.append({"method": (a.method or "GET").upper(), "url": url})

    # 安全上限，避免本地环境被打爆（与前端 Slider 上限一致：并发 ≤50、时长 ≤30s）
    users = min(g.users, 50)
    duration = min(g.duration_sec, 30)

    # 优先 Locust（真用 locust）；未安装或执行失败则降级 httpx+线程池
    metrics = None
    if locust_runner.locust_available():
        try:
            metrics = await run_in_threadpool(
                locust_runner.run_with_locust, targets, users, duration
            )
        except Exception:  # noqa: BLE001
            metrics = None  # 降级
    if metrics is None:
        metrics = await run_in_threadpool(_run_load, targets, users, duration)

    # 采集被测端服务器 CPU：若计划配置了 metrics_url 则真拉取；否则保持 None 并如实标注。
    plan = await db.get(PerfPlan, g.plan_id)
    metrics_url = plan.metrics_url if plan else None
    cpu_used = await run_in_threadpool(collect_cpu, metrics_url)
    metrics["cpu_used"] = cpu_used
    metrics["cpu_source"] = "metrics_url" if cpu_used is not None else "未配置采集端点"

    result = PerfResult(
        plan_id=g.plan_id,
        metrics=json.dumps(metrics, ensure_ascii=False),
        avg_rt_ms=int(metrics.get("avg_rt_ms", 0)),
        tps=int(metrics.get("tps", 0)),
        error_rate=metrics.get("error_rate", 0),  # 百分比浮点存储
    )
    db.add(result)
    await db.flush()
    await db.refresh(result)

    return {
        "code": 200,
        "message": f"压测完成（引擎：{metrics.get('engine', 'httpx')}）",
        "data": {
            "result_id": result.id,
            "plan_id": g.plan_id,
            "users": users,
            "duration_sec": duration,
            "metrics": metrics,
        },
    }


@router.get("/plans/{plan_id}/results")
async def list_results(
    plan_id: int,
    _: User = Depends(get_current_user_dep),
    db: AsyncSession = Depends(get_db),
):
    """压测结果历史。"""
    rows = await db.execute(
        select(PerfResult).where(PerfResult.plan_id == plan_id).order_by(PerfResult.id.desc())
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
                "tps": r.tps,
                "avg_rt_ms": r.avg_rt_ms,
                "error_rate": float(r.error_rate),  # 百分比，与 run_perf 返回的 metrics.error_rate 口径一致
                "metrics": m,
                "created_at": r.created_at.isoformat() if r.created_at else None,
            }
        )
    return {"code": 200, "message": "success", "data": out}
