"""性能测试 API：计划/线程组 CRUD + 压测执行（后台 run + SSE 实时进度）。

引擎两条路（实现都在 services 层）：装了 locust 就用 locust（**跑在子进程里**，见
services/locust_runner 模块头：import locust 会 monkey patch 当前进程并在多线程进程里
死锁），没装则降级 httpx + 线程池（services/perf_httpx）。两条路的指标汇总共用
`locust_runner.summarize`，避免换引擎数字口径漂移。

执行是**异步**的：`POST /perf/run` 建结果行（status=running）就返回 result_id，
压测在 services/perf_runs 的后台任务里跑，前端连 `GET /results/{id}/stream`（SSE）
看逐秒进度，`POST /results/{id}/stop` 可中途叫停。响应里不再带 metrics——
那是 SSE 终态帧的事。
"""
import json
import os

from fastapi import APIRouter, Depends, Response
from pydantic import BaseModel
from sqlalchemy import delete as sa_delete
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from starlette.concurrency import run_in_threadpool
from starlette.responses import StreamingResponse

from app.api.v1.auth import get_current_user_dep, require_permission
from app.config import settings
from app.core.body import parse_body_payload
from app.core.exceptions import BadRequestError, ConflictError, NotFoundError
from app.core.kv import parse_kv_map
from app.core.sse import SSE_HEADERS
from app.database import get_db
from app.models.execution import PerfPlan, PerfResult, PerfThreadGroup
from app.models.project import DBConnection, Environment, ParamDataset
from app.models.system import User
from app.models.testdesign import Api
from app.services import perf_report, perf_runs
from app.services import param_data
from app.services.perf_scenario import weighted_sequence

router = APIRouter(prefix="/perf", tags=["性能测试"])

# 前置条件执行时机的合法取值（与 PerfThreadGroup.pre_mode 一致）。存的是字符串而不是枚举：
# 这张表的其它“模式”字段（body_kind 等）都是裸字符串，为一列引入枚举不值得。
_PRE_MODES = {"on_start", "per_request"}


# ==================== 计划 ====================
class PlanIn(BaseModel):
    project_id: int
    name: str
    description: str | None = None
    # 被测端 CPU 指标采集端点（可选），由数字网关返回 {"cpu": 0~100}
    metrics_url: str | None = None
    # SSH 采集通道（可选，与 metrics_url 二选一，SSH 优先）：ip/端口/账号/密码。
    # 密码在 create_plan 里用 core.crypto 加密落库，响应里**永不回传**（回 has_ssh 标记）。
    ssh_host: str | None = None
    ssh_port: int | None = None
    ssh_username: str | None = None
    ssh_password: str | None = None
    # 私钥文件路径（后端服务器本地路径，与密码二选一；都配时密钥优先）
    ssh_key_path: str | None = None


@router.get("/plans")
async def list_plans(
    project_id: int | None = None,
    _: User = Depends(require_permission("perf:run")),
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
                "has_ssh": bool(p.ssh_host),
                "ssh": {
                    "host": p.ssh_host,
                    "port": p.ssh_port or 22,
                    "username": p.ssh_username,
                    "key_path": p.ssh_key_path,
                    "has_password": bool(p.ssh_password_encrypted),
                } if p.ssh_host else None,
                "group_count": len(groups),
                "created_at": p.created_at.isoformat() if p.created_at else None,
            }
        )
    return {"code": 200, "message": "success", "data": out}


@router.post("/plans")
async def create_plan(
    data: PlanIn,
    _: User = Depends(require_permission("perf:run")),
    db: AsyncSession = Depends(get_db),
):
    """新建性能计划。"""
    dump = data.model_dump()
    ssh_password = dump.pop("ssh_password", None)
    if not (dump.get("ssh_host") or "").strip():
        dump["ssh_host"] = dump["ssh_username"] = None
        dump["ssh_port"] = None
        dump["ssh_key_path"] = None
    p = PerfPlan(**dump)
    if p.ssh_host and ssh_password:
        from app.core.crypto import encrypt

        p.ssh_password_encrypted = encrypt(ssh_password)
    db.add(p)
    await db.flush()
    await db.refresh(p)
    return {"code": 200, "message": "已创建", "data": {"id": p.id, "name": p.name}}


@router.delete("/plans/{plan_id}")
async def delete_plan(
    plan_id: int,
    _: User = Depends(require_permission("perf:run")),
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
    _: User = Depends(require_permission("perf:run")),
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
def _parse_group_apis(raw: str | None) -> tuple[list[int], dict[int, int]]:
    """解析线程组 `apis` 列的两种存储形状（读侧永远兼容）：

    * ``[1,2]`` —— 旧形状，全部权重 1；
    * ``[{"api_id":1,"weight":3}, ...]`` —— 加权轮转（2026-09-08 起）。
    返回 ``(api_ids, weights)``，weights 只含自定义权重（缺省视为 1）。
    """
    try:
        parsed = json.loads(raw) if raw else []
    except Exception:  # noqa: BLE001
        parsed = []
    ids: list[int] = []
    weights: dict[int, int] = {}
    for item in parsed or []:
        if isinstance(item, int):
            ids.append(item)
        elif isinstance(item, dict) and isinstance(item.get("api_id"), int):
            ids.append(item["api_id"])
            w = item.get("weight")
            if isinstance(w, int) and w != 1:
                weights[item["api_id"]] = max(1, w)
    return ids, weights


class GroupUpdate(BaseModel):
    """线程组局部更新（编辑弹窗整表提交，字段全可选）。"""

    name: str | None = None
    users: int | None = None
    spawn_rate: int | None = None
    duration_sec: int | None = None
    api_ids: list[int] | None = None
    api_weights: list[int] | None = None
    rps: int | None = None
    param_dataset_id: int | None = None
    stages: list[dict] | None = None
    sla_tps: int | None = None
    sla_p95_ms: int | None = None
    sla_error_rate: float | None = None
    # 前置执行时机：on_start（默认）/ per_request。校验在 update_group 里做。
    pre_mode: str | None = None


class GroupIn(BaseModel):
    name: str
    users: int = 10
    spawn_rate: int = 1
    duration_sec: int = 10
    api_ids: list[int] = []
    # 接口权重（与 api_ids 等长或为空）：全部缺省/为 1 时存旧形状 [1,2]，
    # 有自定义权重才存 [{"api_id","weight"}]——不认老代码的读侧。
    api_weights: list[int] = []
    # 目标 RPS（可选）：设置后按吞吐量目标压（均摊到每用户），留空全速压
    rps: int | None = None
    # 参数化数据集（可选）：一个虚拟用户绑定一行
    param_dataset_id: int | None = None
    # 阶梯加压阶段表（可选，非空 = 阶梯模式）：[{users, ramp_sec, hold_sec}, ...]
    stages: list[dict] | None = None
    # SLA 门限（可选，全空 = 不设门槛）：TPS 下限 / P95 上限 / 错误率上限（%）
    sla_tps: int | None = None
    sla_p95_ms: int | None = None
    sla_error_rate: float | None = None
    # 前置条件执行时机：on_start = 每虚拟用户一次（默认，既有行为）；
    # per_request = 每请求一次（验证码等一次性凭据必须用，代价是吞吐降一个量级）
    pre_mode: str = "on_start"


@router.get("/plans/{plan_id}/groups")
async def list_groups(
    plan_id: int,
    _: User = Depends(require_permission("perf:run")),
    db: AsyncSession = Depends(get_db),
):
    """线程组列表。"""
    rows = await db.execute(
        select(PerfThreadGroup).where(PerfThreadGroup.plan_id == plan_id)
    )
    out = []
    for g in rows.scalars().all():
        api_ids, weights = _parse_group_apis(g.apis)
        out.append(
            {
                "id": g.id,
                "plan_id": g.plan_id,
                "name": g.name,
                "users": g.users,
                "spawn_rate": g.spawn_rate,
                "duration_sec": g.duration_sec,
                "api_ids": api_ids,
                # 统一回与 api_ids 等长的数组（没有自定义权重的位填 1），前端好渲染
                "api_weights": [weights.get(a, 1) for a in api_ids],
                "rps": g.rps,
                "stages": (json.loads(g.stages) if g.stages else []),
                "param_dataset_id": g.param_dataset_id,
                "sla_tps": g.sla_tps,
                "sla_p95_ms": g.sla_p95_ms,
                "sla_error_rate": g.sla_error_rate,
                "pre_mode": g.pre_mode,
            }
        )
    return {"code": 200, "message": "success", "data": out}


@router.get("/plans/{plan_id}/groups/{group_id}")
async def get_group(
    plan_id: int,
    group_id: int,
    _: User = Depends(require_permission("perf:run")),
    db: AsyncSession = Depends(get_db),
):
    """单个线程组详情（编辑弹窗的数据源，形状与 list_groups 的元素一致）。"""
    g = await db.get(PerfThreadGroup, group_id)
    if not g or g.plan_id != plan_id:
        raise NotFoundError("线程组不存在")
    api_ids, weights = _parse_group_apis(g.apis)
    return {
        "code": 200,
        "message": "success",
        "data": {
            "id": g.id,
            "plan_id": g.plan_id,
            "name": g.name,
            "users": g.users,
            "spawn_rate": g.spawn_rate,
            "duration_sec": g.duration_sec,
            "api_ids": api_ids,
            "api_weights": [weights.get(a, 1) for a in api_ids],
            "rps": g.rps,
            "stages": (json.loads(g.stages) if g.stages else []),
            "param_dataset_id": g.param_dataset_id,
            "sla_tps": g.sla_tps,
            "sla_p95_ms": g.sla_p95_ms,
            "sla_error_rate": g.sla_error_rate,
            "pre_mode": g.pre_mode,
        },
    }


@router.put("/plans/{plan_id}/groups/{group_id}")
async def update_group(
    plan_id: int,
    group_id: int,
    data: GroupUpdate,
    _: User = Depends(require_permission("perf:run")),
    db: AsyncSession = Depends(get_db),
):
    """编辑线程组（复用 create_group 的校验与存储形状逻辑）。"""
    g = await db.get(PerfThreadGroup, group_id)
    if not g or g.plan_id != plan_id:
        raise NotFoundError("线程组不存在")

    if data.name is not None:
        name = data.name.strip()
        if not name:
            raise BadRequestError("线程组名称不能为空")
        g.name = name

    stages_json = g.stages
    if data.stages is not None:
        cleaned: list[dict] = []
        for s in data.stages:
            try:
                u = int(s.get("users") or 0)
                ramp = float(s.get("ramp_sec") or 0)
                hold = float(s.get("hold_sec") or 0)
            except (TypeError, ValueError):
                raise BadRequestError("阶梯阶段格式错误：users/ramp_sec/hold_sec 必须是数字")
            if u < 0 or ramp < 0 or hold < 0:
                raise BadRequestError("阶梯阶段的 users/ramp_sec/hold_sec 不能为负")
            if ramp <= 0 and hold <= 0:
                continue
            cleaned.append({"users": u, "ramp_sec": ramp, "hold_sec": hold})
        if data.stages and not cleaned:
            raise BadRequestError("阶梯阶段表不能为空（至少一个 ramp/hold > 0 的阶段）")
        stages_json = json.dumps(cleaned) if cleaned else None
        g.stages = stages_json

    if data.users is not None:
        g.users = data.users
    if data.spawn_rate is not None:
        g.spawn_rate = data.spawn_rate
    if data.duration_sec is not None:
        g.duration_sec = data.duration_sec
    if "rps" in data.model_fields_set:
        if data.rps is not None and data.rps < 1:
            raise BadRequestError("目标 RPS 必须 ≥1，或留空不限速")
        g.rps = data.rps
    if data.api_ids is not None:
        weights = data.api_weights or []
        paired = list(zip(data.api_ids, weights)) if len(weights) == len(data.api_ids) else []
        if any(w != 1 for _, w in paired):
            g.apis = json.dumps([{"api_id": a, "weight": max(1, w)} for a, w in paired])
        else:
            g.apis = json.dumps(data.api_ids)
    if "param_dataset_id" in data.model_fields_set:
        g.param_dataset_id = data.param_dataset_id
    if data.sla_tps is not None:
        g.sla_tps = data.sla_tps
    if data.sla_p95_ms is not None:
        g.sla_p95_ms = data.sla_p95_ms
    if data.sla_error_rate is not None:
        g.sla_error_rate = data.sla_error_rate
    if data.pre_mode is not None:
        if data.pre_mode not in _PRE_MODES:
            raise BadRequestError(
                "前置执行时机只能是 " + " / ".join(sorted(_PRE_MODES))
            )
        g.pre_mode = data.pre_mode

    await db.flush()
    await db.commit()  # 编辑立即生效（请求级 get_db 也会 commit；测试直调函数时靠它）
    await db.refresh(g)
    api_ids, weights = _parse_group_apis(g.apis)
    return {
        "code": 200,
        "message": "已保存",
        "data": {
            "id": g.id,
            "plan_id": g.plan_id,
            "name": g.name,
            "users": g.users,
            "spawn_rate": g.spawn_rate,
            "duration_sec": g.duration_sec,
            "api_ids": api_ids,
            "api_weights": [weights.get(a, 1) for a in api_ids],
            "rps": g.rps,
            "stages": (json.loads(g.stages) if g.stages else []),
            "param_dataset_id": g.param_dataset_id,
            "sla_tps": g.sla_tps,
            "sla_p95_ms": g.sla_p95_ms,
            "sla_error_rate": g.sla_error_rate,
            "pre_mode": g.pre_mode,
        },
    }


@router.post("/plans/{plan_id}/groups")
async def create_group(
    plan_id: int,
    data: GroupIn,
    _: User = Depends(require_permission("perf:run")),
    db: AsyncSession = Depends(get_db),
):
    """新增线程组（引用接口管理的接口）。"""
    p = await db.get(PerfPlan, plan_id)
    if not p:
        raise NotFoundError("计划不存在")
    if data.rps is not None and data.rps < 1:
        raise BadRequestError("目标 RPS 必须 ≥1，或留空不限速")
    if data.pre_mode not in _PRE_MODES:
        raise BadRequestError("前置执行时机只能是 " + " / ".join(sorted(_PRE_MODES)))
    stages_json: str | None = None
    if data.stages:
        cleaned: list[dict] = []
        prev_users = 0
        for s in data.stages:
            try:
                u = int(s.get("users") or 0)
                ramp = float(s.get("ramp_sec") or 0)
                hold = float(s.get("hold_sec") or 0)
            except (TypeError, ValueError):
                raise BadRequestError("阶梯阶段格式错误：users/ramp_sec/hold_sec 必须是数字")
            if u < 0 or ramp < 0 or hold < 0:
                raise BadRequestError("阶梯阶段的 users/ramp_sec/hold_sec 不能为负")
            if ramp <= 0 and hold <= 0:
                continue
            # 爬坡方向允许回落（ramp-down），但 users 必须递增或回落都从上一阶段出发，
            # 这里只要求同向单调不强制；记录 prev 供前端展示
            prev_users = u
            cleaned.append({"users": u, "ramp_sec": ramp, "hold_sec": hold})
        if not cleaned:
            raise BadRequestError("阶梯阶段表不能为空（至少一个 ramp/hold > 0 的阶段）")
        stages_json = json.dumps(cleaned)
    # 存储形状见 _parse_group_apis：全 1 权重回旧形状 [1,2]（历史行读出来一致），
    # 有自定义权重才用对象形状。长度不齐按缺省 1 处理，不让配置错误拦住建组。
    weights = data.api_weights or []
    paired = list(zip(data.api_ids, weights)) if len(weights) == len(data.api_ids) else []
    if any(w != 1 for _, w in paired):
        apis_json = json.dumps([{"api_id": a, "weight": max(1, w)} for a, w in paired])
    else:
        apis_json = json.dumps(data.api_ids)
    g = PerfThreadGroup(
        plan_id=plan_id,
        name=data.name,
        users=data.users,
        spawn_rate=data.spawn_rate,
        duration_sec=data.duration_sec,
        apis=apis_json,
        rps=data.rps,
        stages=stages_json,
        param_dataset_id=data.param_dataset_id,
        sla_tps=data.sla_tps,
        sla_p95_ms=data.sla_p95_ms,
        sla_error_rate=data.sla_error_rate,
        pre_mode=data.pre_mode,
    )
    db.add(g)
    await db.flush()
    await db.refresh(g)
    return {"code": 200, "message": "已创建", "data": {"id": g.id}}


@router.delete("/groups/{group_id}")
async def delete_group(
    group_id: int,
    mode: str = "all",
    _: User = Depends(require_permission("perf:run")),
    db: AsyncSession = Depends(get_db),
):
    """删除线程组。

    :param mode: all = 组 + 它的全部压测结果行 + 磁盘报告目录（真删）；
        report = 只删该组全部结果的磁盘报告目录（组与结果保留）。
    """
    g = await db.get(PerfThreadGroup, group_id)
    if not g:
        raise NotFoundError("线程组不存在")
    plan_id = g.plan_id

    if mode == "report":
        # 只删报告文件：结果行保留（历史指标/请求历史不丢）
        rows = await db.execute(select(PerfResult.id).where(PerfResult.group_id == group_id))
        for (rid,) in rows.all():
            perf_report.purge_perf_report(rid)
        await db.commit()
        return {"code": 200, "message": "该组的压测报告已删除（结果数据保留）",
                "data": {"id": group_id, "mode": mode}}

    # all：先删磁盘报告，再删结果行，最后删组（结果行的报告目录不能留成孤儿）
    rows = await db.execute(select(PerfResult.id).where(PerfResult.group_id == group_id))
    for (rid,) in rows.all():
        perf_report.purge_perf_report(rid)
    await db.execute(sa_delete(PerfResult).where(PerfResult.group_id == group_id))
    await db.delete(g)
    await db.commit()
    return {"code": 200, "message": "线程组及其全部压测结果、报告已彻底删除",
            "data": {"id": group_id, "mode": mode, "plan_id": plan_id}}


# ==================== 压测执行 ====================
# httpx 降级引擎（_httpx_kwargs / _shared_ssl_context / _run_load）已搬到
# services/perf_httpx.py：后台调度（services/perf_runs）要同时调两个引擎，
# 引擎实现留在 API 层会造成 services → api 的循环导入。


class RunPerfIn(BaseModel):
    group_id: int
    env_id: int | None = None


@router.get("/limits")
async def perf_limits(_: User = Depends(require_permission("perf:run"))):
    """压测上限（前端 Slider 的数据源）。

    后端 clamp 与前端 Slider 读**同一组配置**：当年前端 Slider 放到 600s、后端静默截
    30s 的口径漂移，就是两端各写一个上限造成的——现在前端从这个端点拿值，上限只
    写在 config 一处。
    """
    return {
        "code": 200,
        "message": "success",
        "data": {
            "max_users": settings.PERF_MAX_USERS,
            "max_duration_sec": settings.PERF_MAX_DURATION_SEC,
            "max_concurrent_runs": settings.PERF_MAX_CONCURRENT_RUNS,
            # 当前引擎模式（local / distributed）：配置项即事实，worker 是否真在线
            # 由引擎运行期判断并降级注明——limits 只回答"配了什么"
            "engine": settings.PERF_ENGINE,
        },
    }


def _clamp_users(value: int) -> int:
    """PERF_MAX_USERS 的 clamp（0 = 不限制）。阶梯模式下 users 是遗留字段，同样 clamp。"""
    cap = settings.PERF_MAX_USERS
    return min(value, cap) if cap and cap > 0 else value


def _clamp_duration(value: int) -> int:
    """PERF_MAX_DURATION_SEC 的 clamp（0 = 不限制）。阶梯模式不使用此值。"""
    cap = settings.PERF_MAX_DURATION_SEC
    return min(value, cap) if cap and cap > 0 else value


def _schedule_total_for(g: PerfThreadGroup) -> float | None:
    """线程组的有效总时长：阶梯模式取段表总长；简单模式返回 None（前端用 duration_sec）。"""
    if not g.stages:
        return None
    try:
        from app.services.perf_scenario import schedule_from, schedule_total

        return schedule_total(
            schedule_from(json.loads(g.stages), fallback_users=g.users,
                          fallback_duration=g.duration_sec)
        )
    except Exception:  # noqa: BLE001  脏数据不拦立案
        return None


def _ssh_snapshot(plan: PerfPlan | None) -> dict | None:
    """计划上的 SSH 采集配置快照（密码就地解密）。run_perf_group_sync（定时/CI）复用。"""
    if plan is None or not plan.ssh_host:
        return None
    from app.core.crypto import decrypt

    try:
        pw = decrypt(plan.ssh_password_encrypted) if plan.ssh_password_encrypted else None
    except Exception:  # noqa: BLE001  解不开按无密码（可能配了私钥）
        pw = plan.ssh_password_encrypted
    key_path = plan.ssh_key_path or None
    return {
        "host": plan.ssh_host,
        "port": plan.ssh_port or 22,
        "username": plan.ssh_username or "root",
        "password": pw,
        # 密钥优先：asyncssh client_keys 配了就用密钥，password 仅作回退
        "client_keys": [key_path] if key_path and os.path.isfile(key_path) else None,
    }


async def assemble_targets(
    db: AsyncSession, g: PerfThreadGroup, env_id: int | None
) -> tuple[list[dict], list[dict[str, str]], int | None, dict[str, str]]:
    """把线程组配置组装成引擎入参：``(targets, dataset_rows, rps, base_vars)``。

    三条触发路径共用（手动 /perf/run、定时 run_task_once、CI Webhook）——这是一次
    重构：此前组装内联在 run_perf 里，定时/CI 接入时只能复制一份，"同一线程组从
    三条路压出来的东西不一样"这种分叉必然出现，故提到模块级。

    断言/提取器直接继承接口资产上的配置（单源，与功能测试/接口调试同一份实现）；
    db 型断言在压测里不成立（子进程连不了库、也不该把断言压成连接池压测），组装时过滤。
    数据集行在这里解析好（API 层，有库有密钥）——子进程经 build_child_env 剥掉了
    DATABASE_URL/SECRET_KEY，连不了库也解不了密。

    ``base_vars`` = 项目全局变量，取自 `services/variables.py` 那个**取数单点**（功能
    测试与接口调试用的同一份）。少了它，接口级前置脚本里的 ``variables.get("x")``
    在压测里恒为 None——「调试页跑得好好的、压测却前置全失败」正是这么来的。
    """
    try:
        api_ids, custom_weights = _parse_group_apis(g.apis)
    except Exception:  # noqa: BLE001
        api_ids, custom_weights = [], {}
    if not api_ids:
        raise NotFoundError("线程组未配置接口")

    rows = await db.execute(select(Api).where(Api.id.in_(api_ids)))
    apis = rows.scalars().all()
    if not apis:
        raise NotFoundError("引用的接口不存在")
    # 按 apis 列里配置的顺序排（数据库 in_ 查询不保序，权重对位依赖它）
    order = {a.id: i for i, a in enumerate(apis)}
    apis = sorted(apis, key=lambda a: api_ids.index(a.id) if a.id in api_ids else order[a.id])

    base_url = ""
    env_headers: dict[str, str] = {}
    if env_id:
        env = await db.get(Environment, env_id)
        if env:
            base_url = env.base_url.rstrip("/")
            env_headers = parse_kv_map(env.headers)

    # 目标带上接口资产的 headers/params/body：旧实现只发 method+url，于是任何需要
    # 认证头或请求体的接口（POST /login 这类）压出来的全是 4xx，测的是错误路径不是性能。
    # 这里存**原始模板**（可能含 ${$uuid} 等内置函数），真正的渲染在每次发请求前由
    # 引擎做：用户变量（数据行/提取产出）每请求渲染，内置函数每请求新值。
    targets = []
    for a in apis:
        url = a.path if a.path.startswith("http") else base_url + "/" + a.path.lstrip("/")
        kind, body = parse_body_payload(a.body)
        try:
            assertions = [x for x in (json.loads(a.assertions) if a.assertions else []) if x]
        except Exception:  # noqa: BLE001
            assertions = []
        assertions = [x for x in assertions if x.get("type") != "db"]
        try:
            extractors = [x for x in (json.loads(a.extractors) if a.extractors else []) if x]
        except Exception:  # noqa: BLE001
            extractors = []
        targets.append(
            {
                "method": (a.method or "GET").upper(),
                "url": url,
                # 环境级 headers 最低优先，接口自己的覆盖（与 api_runner._merge_headers 同序）
                "headers": {**env_headers, **parse_kv_map(a.headers)},
                "params": parse_kv_map(a.params),
                "body_kind": kind,
                "body": body,
                **({"assertions": assertions} if assertions else {}),
                **({"extractors": extractors} if extractors else {}),
                # 接口级前置脚本（资产自带 setup）：与断言/提取器同一套单源继承。
                # 执行时机由线程组的 ``pre_mode`` 决定，随脚本一起挂在 target 上：
                # 引擎本就按 target 迭代前置，放这里比另开一个参数穿三条引擎干净。
                #   on_start   —— 每个虚拟用户启动时跑一次（默认），适合 token 这类可复用凭据；
                #   per_request —— 每次请求前跑一次，验证码/nonce 这类一次性凭据必须用。
                **({"pre_script": a.pre_script, "pre_language": a.pre_language,
                    "pre_mode": g.pre_mode}
                   if (a.pre_script or "").strip() else {}),
            }
        )

    # 加权轮转：权重展开成 [A,A,B] 序列交给引擎取模（确定性，多接口流量比=权重比）
    weights = [custom_weights.get(a.id, 1) for a in apis]
    targets = weighted_sequence(targets, weights if any(w != 1 for w in weights) else None)

    # 参数化数据集：行在这里解析好（API 层，有库有密钥），序列化进引擎配置——
    # 子进程经 build_child_env 剥掉了 DATABASE_URL/SECRET_KEY，连不了库也解不了密。
    dataset_rows: list[dict[str, str]] = []
    if g.param_dataset_id:
        ds = await db.get(ParamDataset, g.param_dataset_id)
        if ds is None:
            raise NotFoundError("线程组绑定的参数化数据集不存在")
        db_urls: dict[int, str] = {}
        if ds.source == "sql" and ds.db_conn_id:
            plan_row = await db.get(PerfPlan, g.plan_id)
            conn = await db.get(DBConnection, ds.db_conn_id)
            if conn is None or (conn.project_id not in (None, plan_row.project_id if plan_row else None)):
                raise BadRequestError("数据集绑定的数据库连接不存在或不属于当前项目")
            from app.core.crypto import decrypt
            from app.services.dbconn import build_url

            try:
                pw = decrypt(conn.password)  # 兼容旧明文
            except Exception:  # noqa: BLE001
                pw = conn.password
            db_urls[conn.id] = build_url(
                conn.dialect, host=conn.host, port=conn.port,
                username=conn.username, password=pw, database=conn.database,
            )
        # SQL 源真连库取数（阻塞）→ threadpool；manual 源纯 JSON 解析 → 直接调
        if ds.source == "sql":
            resolved_rows, ds_notes = await run_in_threadpool(
                param_data.resolve_rows, ds, db_urls, None
            )
        else:
            resolved_rows, ds_notes = param_data.resolve_rows(ds, db_urls=db_urls)
        if not resolved_rows:
            raise BadRequestError(
                "参数化数据集没有可用数据行：" + "；".join(ds_notes or ["未知原因"])
            )
        dataset_rows = [r["values"] for r in resolved_rows]

    # 项目全局变量：与功能测试/接口调试同一个取数单点，否则同一份前置脚本
    # 在调试页能取到 ${captcha_base}、在压测里取到 None。只取变量表（第一项）：
    # 参数化数据集走线程组自己的 param_dataset_id，不走项目变量那条迭代语义。
    plan_for_vars = await db.get(PerfPlan, g.plan_id)
    base_vars: dict[str, str] = {}
    if plan_for_vars is not None:
        from app.services.variables import load_project_variables

        base_vars, _, _ = await load_project_variables(db, plan_for_vars.project_id)

    rps = g.rps if g.rps and g.rps >= 1 else None
    return targets, dataset_rows, rps, base_vars


@router.post("/run")
async def run_perf(
    payload: RunPerfIn,
    current: User = Depends(require_permission("perf:run")),
    db: AsyncSession = Depends(get_db),
):
    """立案并启动一次后台压测，立即返回 result_id（不等跑完）。

    实时进度走 `GET /results/{result_id}/stream`（SSE 逐秒帧），中途可
    `POST /results/{result_id}/stop` 叫停；结果落库由后台任务负责。
    """
    g = await db.get(PerfThreadGroup, payload.group_id)
    if not g:
        raise NotFoundError("线程组不存在")

    targets, dataset_rows, rps, base_vars = await assemble_targets(db, g, payload.env_id)

    # 上限在 config 一处（PERF_MAX_*，0=不限），前端经 /perf/limits 读同一组数
    users = _clamp_users(g.users)
    duration = _clamp_duration(g.duration_sec)
    spawn_rate = max(1, min(g.spawn_rate or 1, users))

    if perf_runs.live_run_count() >= settings.PERF_MAX_CONCURRENT_RUNS:
        raise ConflictError(
            f"已有压测在运行（同排上限 {settings.PERF_MAX_CONCURRENT_RUNS}），"
            "等它结束或先停止再试"
        )

    plan = await db.get(PerfPlan, g.plan_id)
    result = PerfResult(
        plan_id=g.plan_id,
        group_id=g.id,
        # 开跑前就落库（前端拿 result_id 挂 SSE 流），跑完由后台任务回写终态
        status="running",
        metrics=None,
        error=None,
    )
    db.add(result)
    await db.flush()
    await db.refresh(result)
    # 显式提交：get_db 的 commit 在响应之后，而后台任务第一帧 tick 转眼就来——
    # 若等响应路径提交，快速失败的压测可能先于 commit 回写终态，读到"行还不存在"。
    await db.commit()

    perf_runs.start_run(
        result.id,
        plan_id=g.plan_id,
        group_id=g.id,
        plan_name=plan.name if plan else f"计划 #{g.plan_id}",
        group_name=g.name,
        user_id=current.id,
        metrics_url=plan.metrics_url if plan else None,
        ssh=_ssh_snapshot(plan) if plan else None,
        exec_targets=targets,
        exec_users=users,
        exec_duration=duration,
        exec_spawn_rate=spawn_rate,
        exec_rps=rps,
        exec_dataset_rows=dataset_rows,
        exec_base_vars=base_vars,
        exec_stages=(json.loads(g.stages) if g.stages else []),
        sla={
            "tps": g.sla_tps,
            "p95_ms": g.sla_p95_ms,
            "error_rate": g.sla_error_rate,
        },
    )

    return {
        "code": 200,
        "message": "压测已开始",
        "data": {
            "result_id": result.id,
            "plan_id": g.plan_id,
            "group_id": g.id,
            "status": "running",
            "users": users,
            "duration_sec": duration,
            "spawn_rate": spawn_rate,
            "rps": rps,
            "dataset_rows": len(dataset_rows),
            # 阶梯模式：总时长以段表为准（前端实时面板用它显示"第几秒/共几秒"）
            "stages": (json.loads(g.stages) if g.stages else []),
            "total_duration_sec": _schedule_total_for(g),
        },
    }


@router.post("/results/{result_id}/stop")
async def stop_result(
    result_id: int,
    _: User = Depends(require_permission("perf:run")),
    db: AsyncSession = Depends(get_db),
):
    """请求停止一次在跑的压测（优雅：已采样本照常落库，status=stopped）。"""
    r = await db.get(PerfResult, result_id)
    if not r:
        raise NotFoundError("压测结果不存在")
    run = perf_runs.stop(result_id)
    if run is None:
        if r.status == "running":
            # 行说在跑、内存里没有 run：后台进程重启过（单进程边界，见 perf_runs 模块头）。
            # 与其让前端对着一条永远等不到终帧的流转圈，不如就地判死。
            r.status = "failed"
            r.error = "后端进程已重启，这次压测中断"
            await db.flush()
            return {"code": 200, "message": "该压测已不在运行（进程重启过，已判为失败）",
                    "data": {"result_id": result_id, "status": "failed"}}
        return {"code": 200, "message": "该压测不在运行中",
                "data": {"result_id": result_id, "status": r.status}}
    return {"code": 200, "message": "停止请求已发出，正在等待引擎收工",
            "data": {"result_id": result_id, "status": "stopping"}}


async def _history_frame(r: PerfResult):
    """历史回放：run 不在内存时（进程重启过/早已结束），按 DB 状态发一帧终态即收线。"""
    try:
        metrics = json.loads(r.metrics) if r.metrics else None
    except Exception:  # noqa: BLE001
        metrics = None
    payload: dict = {"type": r.status, "result_id": r.id}
    if r.error:
        payload["error"] = r.error
    if metrics is not None and r.status in ("done", "stopped"):
        payload["metrics"] = metrics
    yield perf_runs.sse(payload)


@router.get("/results/{result_id}/stream")
async def stream_result(
    result_id: int,
    _: User = Depends(require_permission("perf:run")),
    db: AsyncSession = Depends(get_db),
):
    """订阅一次压测的实时进度（SSE，帧协议见 services/perf_runs 模块头）。

    三种情形都给得出确定答案，不让前端靠超时猜：
    * run 在内存（在跑 / TTL 内刚结束）→ 帧重放 + 跟随到终态；
    * run 不在内存但 DB 已终态 → 单帧历史回放（刷新页面/进程重启后走这条）；
    * DB 里 running 但 run 丢了 → 一帧 failed 说明进程重启过，前端立刻收线。
    """
    r = await db.get(PerfResult, result_id)
    if not r:
        raise NotFoundError("压测结果不存在")
    if r.status == "running" and perf_runs.get_run(result_id) is None:
        # 进程重启过：如实报告，别让人对着转圈的流等一个永远不会来的终帧
        async def _lost():
            yield perf_runs.sse({
                "type": "failed",
                "result_id": result_id,
                "error": "后端进程已重启，这次压测的实时流丢了",
            })
        return StreamingResponse(_lost(), media_type="text/event-stream", headers=SSE_HEADERS)
    if r.status == "running":
        gen = perf_runs.subscribe(result_id)
    else:
        gen = _history_frame(r)
    return StreamingResponse(gen, media_type="text/event-stream", headers=SSE_HEADERS)


@router.get("/plans/{plan_id}/results")
async def list_results(
    plan_id: int,
    _: User = Depends(require_permission("perf:run")),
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
                "group_id": r.group_id,
                # running 的行还没跑完（metrics 是空的/缺的），前端靠它挂 SSE 流
                "status": r.status,
                "error": r.error,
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
    _: User = Depends(require_permission("perf:run")),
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


@router.delete("/results/{result_id}/report")
async def delete_result_report(
    result_id: int,
    _: User = Depends(require_permission("perf:run")),
    db: AsyncSession = Depends(get_db),
):
    """删除压测报告（真删）：磁盘上的 HTML 报告目录整个移除。

    metrics JSON 保留（请求历史/原始数据仍在），只删"报告"这一呈现层；
    下次点"查看报告"会按剩余 metrics 重新生成。
    """
    r = await db.get(PerfResult, result_id)
    if not r:
        raise NotFoundError("压测结果不存在")
    perf_report.purge_perf_report(result_id)  # 真删：shutil.rmtree 报告目录
    await db.commit()
    return {"code": 200, "message": "报告已删除（真删，可随时重画）",
            "data": {"result_id": result_id}}


@router.delete("/results/{result_id}/requests")
async def delete_result_requests(
    result_id: int,
    _: User = Depends(require_permission("perf:run")),
    db: AsyncSession = Depends(get_db),
):
    """删除请求历史（真删）：metrics JSON 里的 request_samples/error_samples/
    cpu_timeline 全部移除并落库。

    聚合指标（TPS/错误率/分位/timeline）保留——删的是"明细"，不是整条结果。
    metrics JSON 原地重写，老字段不动。
    """
    r = await db.get(PerfResult, result_id)
    if not r:
        raise NotFoundError("压测结果不存在")
    try:
        metrics = json.loads(r.metrics) if r.metrics else {}
    except Exception:  # noqa: BLE001
        metrics = {}
    removed = 0
    for key in ("request_samples", "error_samples", "cpu_timeline"):
        removed += len(metrics.get(key) or [])
        metrics.pop(key, None)
    r.metrics = json.dumps(metrics, ensure_ascii=False)
    await db.commit()
    return {"code": 200, "message": f"请求历史已删除（真删，移除 {removed} 条明细）",
            "data": {"result_id": result_id, "removed": removed}}


@router.delete("/results/{result_id}/all")
async def delete_result_all(
    result_id: int,
    _: User = Depends(require_permission("perf:run")),
    db: AsyncSession = Depends(get_db),
):
    """彻底删除整条压测结果（真删）：结果行 + 磁盘报告目录一起移除。

    与 delete_plan 的差异：只删单条结果，不动计划与线程组。
    """
    r = await db.get(PerfResult, result_id)
    if not r:
        raise NotFoundError("压测结果不存在")
    perf_report.purge_perf_report(result_id)
    await db.delete(r)
    await db.commit()
    return {"code": 200, "message": "结果已彻底删除（报告目录 + 数据行）",
            "data": {"result_id": result_id}}


@router.get("/results/{result_id}/export")
async def export_result(
    result_id: int,
    _: User = Depends(require_permission("perf:run")),
    db: AsyncSession = Depends(get_db),
):
    """一次压测结果的原始数据导出（zip：metrics.json + timeline.csv + per_api.csv）。

    为什么走 fetch + blob 而不是 axios：响应是二进制，axios 的统一剥壳拦截器会把
    Response 换成 data（功能测试报告下载 downloadReport 同款理由）。
    只回终态行：running 行 metrics 为空，导出它等于发一个空 zip。
    """
    r = await db.get(PerfResult, result_id)
    if not r:
        raise NotFoundError("压测结果不存在")
    if r.status == "running":
        raise BadRequestError("压测还在运行，跑完再导出")
    try:
        metrics = json.loads(r.metrics) if r.metrics else {}
    except Exception:  # noqa: BLE001
        metrics = {}

    import csv
    import io
    import zipfile

    # 压测配置快照：复现这次场景不用去翻库（users/rps/stages/sla 都是立案时的值）
    plan_row = await db.get(PerfPlan, r.plan_id)
    group_row = await db.get(PerfThreadGroup, r.group_id) if r.group_id else None
    config = {
        "result_id": r.id,
        "plan": plan_row.name if plan_row else None,
        "group": group_row.name if group_row else None,
        "metrics_url": plan_row.metrics_url if plan_row else None,
        "ssh": _ssh_snapshot(plan_row) if plan_row else None,
        "users": group_row.users if group_row else None,
        "spawn_rate": group_row.spawn_rate if group_row else None,
        "rps": group_row.rps if group_row else None,
        "stages": (json.loads(group_row.stages) if group_row and group_row.stages else []),
        "param_dataset_id": group_row.param_dataset_id if group_row else None,
        "sla": {
            "tps": group_row.sla_tps if group_row else None,
            "p95_ms": group_row.sla_p95_ms if group_row else None,
            "error_rate": group_row.sla_error_rate if group_row else None,
        },
        "created_at": r.created_at.isoformat() if r.created_at else None,
    }
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("metrics.json", json.dumps(metrics, ensure_ascii=False, indent=2))
        zf.writestr("config.json", json.dumps(config, ensure_ascii=False, indent=2))
        timeline = metrics.get("timeline") or []
        if timeline:
            sio = io.StringIO()
            w = csv.DictWriter(sio, fieldnames=list(timeline[0].keys()))
            w.writeheader()
            w.writerows(timeline)
            zf.writestr("timeline.csv", sio.getvalue())
        per_api = metrics.get("per_api") or []
        if per_api:
            sio = io.StringIO()
            w = csv.DictWriter(sio, fieldnames=list(per_api[0].keys()))
            w.writeheader()
            w.writerows(per_api)
            zf.writestr("per_api.csv", sio.getvalue())
        top_errors = metrics.get("top_errors") or []
        if top_errors:
            sio = io.StringIO()
            w = csv.DictWriter(sio, fieldnames=list(top_errors[0].keys()))
            w.writeheader()
            w.writerows(top_errors)
            zf.writestr("top_errors.csv", sio.getvalue())

    filename = f"prism-perf-{result_id}.zip"
    return Response(
        content=buf.getvalue(),
        media_type="application/zip",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )
