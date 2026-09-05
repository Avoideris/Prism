"""性能测试 API：计划/线程组 CRUD + 并发压测执行。

引擎两条路：装了 locust 就用 locust（**跑在子进程里**，见 services/locust_runner
模块头：import locust 会 monkey patch 当前进程并在多线程进程里死锁），没装则降级
httpx + 线程池。两条路的指标汇总共用 `locust_runner.summarize`，避免换引擎数字口径漂移。
"""
import json
import threading
import time

import httpx
from fastapi import APIRouter, Depends
from pydantic import BaseModel
from sqlalchemy import delete as sa_delete
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from starlette.concurrency import run_in_threadpool

from app.api.v1.auth import get_current_user_dep
from app.core.body import parse_body_payload
from app.core.exceptions import NotFoundError
from app.core.kv import parse_kv_map
from app.database import get_db
from app.models.execution import PerfPlan, PerfResult, PerfThreadGroup
from app.models.project import Environment
from app.models.system import User
from app.models.testdesign import Api
from app.services import locust_runner, perf_report
from app.services.perf_metrics import collect_cpu

router = APIRouter(prefix="/perf", tags=["性能测试"])

_SSL_CTX = None
_SSL_LOCK = threading.Lock()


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
    """删除计划（连带线程组与压测结果）。

    压测结果**必须显式删**：ORM 侧刻意没建 PerfPlan.results 关系（否则计划列表要把
    每条结果的 metrics JSON 一起拉出来），而 SQLite 没开 foreign_keys pragma，
    `ondelete="CASCADE"` 在本机是死的——只删父行会把 perf_results 留成孤儿，
    SQLite 还会复用 id，下次新建的计划撞上同一个 id 就"继承"了别人的压测历史。
    线程组反过来不能用 SQL 删：`thread_groups` 是 selectin 关系，db.get 已经把它们
    读进 session 了，先用 SQL 删掉行再 db.delete(p)，ORM 级联会因为"该删 1 行、
    实际匹配 0 行"抛 StaleDataError。顺序：子表在前、父表在后（生产 MySQL 上 FK 真生效）。
    """
    p = await db.get(PerfPlan, plan_id)
    if not p:
        raise NotFoundError("计划不存在")
    # 先把这些结果的报告目录删掉：perf_results 行下面清了，磁盘上的 HTML 报告不能留成孤儿
    # （SQLite 复用 id，孤儿报告会被下一个撞上同 id 的结果当成自己的读出来）。
    res_rows = await db.execute(select(PerfResult.id).where(PerfResult.plan_id == plan_id))
    for (rid,) in res_rows.all():
        perf_report.purge_perf_report(rid)
    await db.execute(sa_delete(PerfResult).where(PerfResult.plan_id == plan_id))
    await db.delete(p)  # 线程组走 ORM 级联（cascade="all, delete-orphan"）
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
def _httpx_kwargs(t: dict) -> dict:
    """target 里的 headers/params/body → httpx 关键字（body_kind 口径见 app.core.body）。"""
    kw: dict = {}
    if t.get("headers"):
        kw["headers"] = t["headers"]
    if t.get("params"):
        kw["params"] = t["params"]
    kind, body = t.get("body_kind"), t.get("body")
    if kind == "json" and body is not None:
        kw["json"] = body
    elif kind == "data" and isinstance(body, dict):
        kw["data"] = body
    elif kind == "content" and isinstance(body, str) and body:
        kw["content"] = body.encode("utf-8")
    return kw


def _shared_ssl_context():
    """全局共享一个 SSL 上下文，给 httpx.Client 复用。

    `httpx.Client()` 每构造一次就重建一遍 SSL 上下文（要读 CA bundle），本机实测
    **550~740ms 一个**，而且跟目标是不是 https 无关。压测里每个用户一个 client，
    50 并发就是 50 次、30 多秒——全落在测量窗口里面：目标侧根本看不到配置的并发数，
    TPS 也被吃掉一大截。传一个预建好的上下文进去后同样的构造是 1.6ms。
    （实测取证：4 个用户 × 1 秒的压测里总请求数只有 2，目标侧在飞峰值恒为 1。）
    """
    global _SSL_CTX
    with _SSL_LOCK:
        if _SSL_CTX is None:
            _SSL_CTX = httpx.create_ssl_context()
    return _SSL_CTX


def _run_load(targets: list[dict], users: int, duration_sec: int, spawn_rate: int = 1) -> dict:
    """并发压测的 httpx 降级实现（同步，放线程池执行）。

    :param targets: [{method, url, headers, params, body_kind, body}]
    :param users: 并发数
    :param duration_sec: 持续秒数
    :param spawn_rate: 每秒启动的用户数——与 locust 同义：第 i 个用户在 i/spawn_rate
        秒时才入场，且总时长仍从起点算（加压期算在里面）。旧实现完全无视这个字段，
        界面上的「每秒启动」是个死配置。
    """
    import concurrent.futures

    samples: list[dict] = []  # list.append 在 CPython 下是原子的，够用；不另加锁
    started_users = 0
    ssl_ctx = _shared_ssl_context()  # 首次构建约 700ms，必须在计时开始前付掉
    deadline = time.time() + duration_sec
    rate = max(1, min(spawn_rate, users))

    def worker(idx: int) -> None:
        nonlocal started_users
        delay = idx / rate
        if delay:
            if time.time() + delay >= deadline:
                return  # 加压没轮到它就到点了，别记进 started_users（并发量要报真的）
            time.sleep(delay)
        started_users += 1
        with httpx.Client(timeout=10, trust_env=False, verify=ssl_ctx) as client:
            i = 0
            while time.time() < deadline:
                # 每请求渲染内置函数（${$uuid} 等）；与 locust 子进程走同一处 render_target
                raw = targets[i % len(targets)]
                t = locust_runner.render_target(raw)
                # name 用原始 method+url（不用渲染后的 url，否则 ${$uuid} 会把统计打散）；
                # 与 locust listener 的 name 同格式，per_api 逐接口明细两条引擎口径一致。
                name = f"{raw.get('method', '')} {raw.get('url', '')}".strip()
                i += 1
                t0 = time.time()
                try:
                    resp = client.request(t["method"], t["url"], **_httpx_kwargs(t))
                    t1 = time.time()
                    # ts 记完成时刻：summarize 用它减 start_ts 落逐秒桶，画 RPS/响应时间时序
                    samples.append(
                        {"rt": (t1 - t0) * 1000, "ok": resp.status_code < 400, "ts": t1,
                         "name": name}
                    )
                except Exception:  # noqa: BLE001
                    t1 = time.time()
                    samples.append({"rt": (t1 - t0) * 1000, "ok": False, "ts": t1, "name": name})

    t_start = time.time()
    with concurrent.futures.ThreadPoolExecutor(max_workers=users) as pool:
        futures = [pool.submit(worker, i) for i in range(users)]
        concurrent.futures.wait(futures)

    return locust_runner.summarize(
        samples,
        elapsed=max(time.time() - t_start, 0.001),
        users=users,
        peak_users=started_users,
        spawn_rate=spawn_rate,
        duration_sec=duration_sec,
        engine="httpx",
        start_ts=t_start,
    )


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
    env_headers: dict[str, str] = {}
    if payload.env_id:
        env = await db.get(Environment, payload.env_id)
        if env:
            base_url = env.base_url.rstrip("/")
            env_headers = parse_kv_map(env.headers)

    # 目标带上接口资产的 headers/params/body：旧实现只发 method+url，于是任何需要
    # 认证头或请求体的接口（POST /login 这类）压出来的全是 4xx，测的是错误路径不是性能。
    # 这里存**原始模板**（可能含 ${$uuid} 等内置函数），真正的渲染在每次发请求前由
    # locust_runner.render_target 做：用户变量不渲染（无用例上下文），内置函数每请求渲染
    # （否则登录 captcha/uuid 会 100 个请求发同一个字面量、全被验证码判失败）。
    targets = []
    for a in apis:
        url = a.path if a.path.startswith("http") else base_url + "/" + a.path.lstrip("/")
        kind, body = parse_body_payload(a.body)
        targets.append(
            {
                "method": (a.method or "GET").upper(),
                "url": url,
                # 环境级 headers 最低优先，接口自己的覆盖（与 api_runner._merge_headers 同序）
                "headers": {**env_headers, **parse_kv_map(a.headers)},
                "params": parse_kv_map(a.params),
                "body_kind": kind,
                "body": body,
            }
        )

    # 安全上限，避免本地环境被打爆（与前端 Slider 上限一致：并发 ≤100、时长 ≤30s）
    users = min(g.users, 100)
    duration = min(g.duration_sec, 30)
    spawn_rate = max(1, min(g.spawn_rate or 1, users))

    # 优先 locust（子进程里跑）；未安装或子进程失败则降级 httpx+线程池。
    # locust_available() 只 find_spec 不 import——import locust 会 monkey patch 本进程
    # 并在多线程下死锁（详见 services/locust_runner 模块头的真机取证）。
    metrics = None
    engine_note: str | None = None
    if locust_runner.locust_available():
        try:
            metrics = await run_in_threadpool(
                locust_runner.run_with_locust, targets, users, duration, spawn_rate
            )
        except Exception as exc:  # noqa: BLE001
            # 降级本身不该是静默的：否则"为什么引擎是 httpx"永远查不出来
            metrics = None
            engine_note = f"locust 不可用，已降级 httpx：{exc}"
    if metrics is None:
        metrics = await run_in_threadpool(_run_load, targets, users, duration, spawn_rate)
    if engine_note:
        metrics["engine_note"] = engine_note

    # 采集被测端服务器 CPU：若计划配置了 metrics_url 则真拉取；否则保持 None 并如实标注。
    plan = await db.get(PerfPlan, g.plan_id)
    metrics_url = plan.metrics_url if plan else None
    cpu_used = await run_in_threadpool(collect_cpu, metrics_url)
    metrics["cpu_used"] = cpu_used
    metrics["cpu_source"] = "metrics_url" if cpu_used is not None else "未配置采集端点"

    result = PerfResult(
        plan_id=g.plan_id,
        metrics=json.dumps(metrics, ensure_ascii=False),
        # 下面两列是给列表排序用的反规范化副本（Integer 列，小数会被截断）；
        # 展示口径一律以 metrics JSON 为准，见 list_results。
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
                # 展示口径以 metrics JSON 为准：tps/avg_rt_ms 的整数列是反规范化副本，
                # 533.24 会被截成 533、不足 1 的 TPS 直接变 0，历史与即时面板对不上。
                "tps": m.get("tps", r.tps),
                "avg_rt_ms": m.get("avg_rt_ms", r.avg_rt_ms),
                "error_rate": float(r.error_rate),  # 百分比，与 run_perf 返回的 metrics.error_rate 口径一致
                "metrics": m,
                "created_at": r.created_at.isoformat() if r.created_at else None,
            }
        )
    return {"code": 200, "message": "success", "data": out}


@router.post("/results/{result_id}/report")
async def generate_result_report(
    result_id: int,
    _: User = Depends(get_current_user_dep),
    db: AsyncSession = Depends(get_db),
):
    """把一次压测结果画成 HTML 报告（汇总卡片 + 逐秒时序图），返回可访问 URL。

    随时可调、可重画（不依赖执行期）：读的是 `PerfResult.metrics` 那份 JSON，
    里面含 summarize 落的 `timeline`。历史记录若早于逐秒采集，报告会如实标注只有汇总指标。
    """
    r = await db.get(PerfResult, result_id)
    if not r:
        raise NotFoundError("压测结果不存在")
    try:
        metrics = json.loads(r.metrics) if r.metrics else {}
    except Exception:  # noqa: BLE001
        metrics = {}

    plan = await db.get(PerfPlan, r.plan_id)
    name = plan.name if plan else f"计划 #{r.plan_id}"
    # 报告抬头的“开始”时间：created_at 经模型层 TypeDecorator 已是本地时区，直接格式化
    started = r.created_at.strftime("%Y-%m-%d %H:%M:%S") if r.created_at else None

    url = await run_in_threadpool(
        perf_report.build_perf_report, result_id, name, metrics, {"started": started}
    )
    return {
        "code": 200,
        "message": "报告已生成",
        "data": {"result_id": result_id, "report_url": url},
    }
