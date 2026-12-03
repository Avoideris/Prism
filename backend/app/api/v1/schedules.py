"""定时任务 API：任务配置 CRUD + 立即执行。

调度本体在 `app.services.scheduler`（进程内常驻循环），执行本体在
`app.services.exec_engine`——本模块只负责「配置进出库」与参数校验。

校验为什么要在这里做全：调度循环里的解析函数对脏数据一律回落而不抛（一个任务的坏数据
不能让整条循环停摆），所以库里进了非法值不会有任何报错，只会静默按默认值跑。
挡住非法值是写入口的责任。
"""
import json

from fastapi import APIRouter, Depends
from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.v1.auth import require_permission
from app.core.exceptions import BadRequestError, NotFoundError
from app.database import get_db
from app.models.execution import ScheduleTask
from app.models.mixins import utcnow
from app.models.system import User
from app.services.scheduler import (
    BROWSERS,
    MODES,
    apply_outcome,
    next_run_for,
    parse_browsers,
    parse_daily_time,
    run_task_once,
)

router = APIRouter(prefix="/schedules", tags=["定时任务"])

TARGET_TYPES = ("cases", "suite", "perf")


class ScheduleIn(BaseModel):
    project_id: int
    name: str
    mode: str = "interval"
    min_minutes: int = 30
    max_minutes: int = 60
    daily_time: str = "02:00"
    jitter_max_minutes: int = 30
    target_type: str = "cases"
    case_ids: list[int] = []
    suite_id: int | None = None
    # 定时压测的目标线程组（target_type="perf" 时生效）
    perf_group_id: int | None = None
    env_id: int | None = None
    browsers: list[str] = ["none"]
    workers: int = 1
    enabled: bool = True


class ScheduleUpdate(BaseModel):
    """局部更新：只改传上来的字段。

    界面上最常用的是行内那个启停开关，它只发 `{"enabled": false}`，所以每个字段都
    必须可缺省——照 `ScheduleIn` 那样必填 `project_id`/`name` 会让开关一路 422
    （CI 触发器那条路由就是这么踩过来的）。`project_id` 刻意不给：换项目等于换一个
    任务，重建即可。
    """

    name: str | None = None
    mode: str | None = None
    min_minutes: int | None = None
    max_minutes: int | None = None
    daily_time: str | None = None
    jitter_max_minutes: int | None = None
    target_type: str | None = None
    case_ids: list[int] | None = None
    suite_id: int | None = None
    perf_group_id: int | None = None
    env_id: int | None = None
    browsers: list[str] | None = None
    workers: int | None = None
    enabled: bool | None = None


def _check_mode(value: str) -> str:
    if value not in MODES:
        raise BadRequestError(f"mode 只能是 {' / '.join(MODES)}，收到 {value!r}")
    return value


def _check_target_type(value: str) -> str:
    """`target_type` 只认 cases / suite / perf。

    调度器按 target_type 分支，写错值不会报错、会静默落到
    用例分支，拿着空 case_ids 建出一份空计划——页面上看着是"跑了但零用例"。
    """
    if value not in TARGET_TYPES:
        raise BadRequestError(f"target_type 只能是 {' / '.join(TARGET_TYPES)}，收到 {value!r}")
    return value


def _check_daily_time(value: str) -> str:
    """校验 "HH:mm" 并归一成两位补零的形状。

    不能直接信 `parse_daily_time` 的回落值：它是为了「脏数据别弄挂循环」而回落到
    02:00 的，在写入口沿用会把用户填错的时间悄悄改成凌晨两点然后回一个 200。
    """
    raw = (value or "").strip()
    hh, mm = parse_daily_time(raw)
    if (hh, mm) == (2, 0) and raw not in ("02:00", "2:00", "2:0", "02:0"):
        raise BadRequestError(f"执行时间需为 HH:mm 形状的 24 小时制时间，收到 {value!r}")
    return f"{hh:02d}:{mm:02d}"


def _check_browsers(values: list[str]) -> str:
    """校验浏览器多选并序列化。返回可直接落库的 JSON 文本。

    顺序原样保留（它就是执行顺序），只去重。一个都没勾等于「不启动本地浏览器」，
    补成 `["none"]` 而不是报错：勾光了复选框是个合理动作，不该弹错。
    """
    picked = list(dict.fromkeys(values or []))
    unknown = [v for v in picked if v not in BROWSERS]
    if unknown:
        raise BadRequestError(
            f"浏览器只能是 {' / '.join(BROWSERS)}，收到 {', '.join(map(repr, unknown))}"
        )
    return json.dumps(picked or ["none"])


def _check_minutes(min_minutes: int, max_minutes: int) -> tuple[int, int]:
    """间隔区间校验。

    调度器会把反向区间夹成 `(min, min)`（否则 `random.randint` 直接抛 ValueError 弄挂
    循环），但那是兜底；在写入口把话说清楚，用户才知道自己填反了。
    """
    if min_minutes < 1:
        raise BadRequestError("最小间隔至少 1 分钟")
    if max_minutes < min_minutes:
        raise BadRequestError(f"最大间隔不能小于最小间隔（{max_minutes} < {min_minutes}）")
    return min_minutes, max_minutes


def _check_target(target_type: str, case_ids: list[int], suite_id: int | None,
                  perf_group_id: int | None = None) -> None:
    """目标非空校验：空目标建出来的是一份零用例计划，跑完还报 passed。"""
    if target_type == "suite":
        if not suite_id:
            raise BadRequestError("按套件执行时必须选择一个测试套件")
    elif target_type == "perf":
        if not perf_group_id:
            raise BadRequestError("定时压测时必须选择一个性能线程组")
    elif not case_ids:
        raise BadRequestError("按用例执行时至少选择一个测试用例")


def _dump(t: ScheduleTask) -> dict:
    """任务出参。`case_ids` / `browsers` 解回数组，前端不必自己 JSON.parse。"""
    try:
        case_ids = json.loads(t.case_ids or "[]")
    except (TypeError, ValueError):
        case_ids = []
    return {
        "id": t.id,
        "project_id": t.project_id,
        "name": t.name,
        "mode": t.mode,
        "min_minutes": t.min_minutes,
        "max_minutes": t.max_minutes,
        "daily_time": t.daily_time,
        "jitter_max_minutes": t.jitter_max_minutes,
        "target_type": t.target_type,
        "case_ids": case_ids,
        "suite_id": t.suite_id,
        "perf_group_id": t.perf_group_id,
        "env_id": t.env_id,
        "browsers": parse_browsers(t.browsers),
        "workers": t.workers,
        "enabled": bool(t.enabled),
        # 时间一律 ISO 串下发（UTC，带偏移量），前端 toLocaleString 自己转本地。
        "next_run_at": t.next_run_at.isoformat() if t.next_run_at else None,
        "last_run_at": t.last_run_at.isoformat() if t.last_run_at else None,
        "last_record_id": t.last_record_id,
        "last_status": t.last_status,
        "last_error": t.last_error,
        "created_at": t.created_at.isoformat() if t.created_at else None,
    }


@router.get("")
async def list_schedules(
    project_id: int | None = None,
    _: User = Depends(require_permission("exec:view")),
    db: AsyncSession = Depends(get_db),
):
    """定时任务列表。"""
    stmt = select(ScheduleTask)
    if project_id is not None:
        stmt = stmt.where(ScheduleTask.project_id == project_id)
    result = await db.execute(stmt.order_by(ScheduleTask.id.desc()))
    return {
        "code": 200,
        "message": "ok",
        "data": [_dump(t) for t in result.scalars().all()],
    }


@router.post("")
async def create_schedule(
    data: ScheduleIn,
    _: User = Depends(require_permission("exec:run")),
    db: AsyncSession = Depends(get_db),
):
    """创建定时任务。"""
    name = data.name.strip()
    if not name:
        raise BadRequestError("任务名称不能为空")
    mode = _check_mode(data.mode)
    target_type = _check_target_type(data.target_type)
    _check_target(target_type, data.case_ids, data.suite_id, data.perf_group_id)
    min_minutes, max_minutes = _check_minutes(data.min_minutes, data.max_minutes)
    if data.jitter_max_minutes < 0:
        raise BadRequestError("随机浮动分钟数不能为负")

    t = ScheduleTask(
        project_id=data.project_id,
        name=name,
        mode=mode,
        min_minutes=min_minutes,
        max_minutes=max_minutes,
        daily_time=_check_daily_time(data.daily_time),
        jitter_max_minutes=data.jitter_max_minutes,
        target_type=target_type,
        case_ids=json.dumps(data.case_ids),
        suite_id=data.suite_id,
        perf_group_id=data.perf_group_id,
        env_id=data.env_id,
        browsers=_check_browsers(data.browsers),
        workers=max(1, min(int(data.workers), 16)),
        enabled=1 if data.enabled else 0,
    )
    # 建时就排好首次时刻，页面立刻能看到「下次执行」（留空要等调度循环下一轮才补，最长 20 秒空窗看着像没生效）
    t.next_run_at = next_run_for(t, now=utcnow())
    db.add(t)
    await db.flush()
    await db.refresh(t)
    return {"code": 200, "message": "已创建", "data": _dump(t)}


@router.put("/{task_id}")
async def update_schedule(
    task_id: int,
    data: ScheduleUpdate,
    _: User = Depends(require_permission("exec:run")),
    db: AsyncSession = Depends(get_db),
):
    """局部更新定时任务（改配置 / 启停）。"""
    t = await db.get(ScheduleTask, task_id)
    if not t:
        raise NotFoundError("定时任务不存在")

    if data.name is not None:
        name = data.name.strip()
        if not name:
            raise BadRequestError("任务名称不能为空")
        t.name = name
    if data.mode is not None:
        t.mode = _check_mode(data.mode)
    if data.min_minutes is not None:
        t.min_minutes = data.min_minutes
    if data.max_minutes is not None:
        t.max_minutes = data.max_minutes
    # 两个值可能只来一个，所以拿合并后的结果校验，而不是各自单独判。
    t.min_minutes, t.max_minutes = _check_minutes(t.min_minutes, t.max_minutes)
    if data.daily_time is not None:
        t.daily_time = _check_daily_time(data.daily_time)
    if data.jitter_max_minutes is not None:
        if data.jitter_max_minutes < 0:
            raise BadRequestError("随机浮动分钟数不能为负")
        t.jitter_max_minutes = data.jitter_max_minutes
    if data.target_type is not None:
        t.target_type = _check_target_type(data.target_type)
    if data.case_ids is not None:
        t.case_ids = json.dumps(data.case_ids)
    # 这两个字段用 model_fields_set 而非 `is not None`：它们可被清空（改回默认环境发的是 null）。行内启停开关只发 {"enabled": ...}，不在 fields_set 里、不受影响
    if "suite_id" in data.model_fields_set:
        t.suite_id = data.suite_id
    if "perf_group_id" in data.model_fields_set:
        t.perf_group_id = data.perf_group_id
    if "env_id" in data.model_fields_set:
        t.env_id = data.env_id
    if data.browsers is not None:
        t.browsers = _check_browsers(data.browsers)
    if data.workers is not None:
        t.workers = max(1, min(int(data.workers), 16))
    if data.enabled is not None:
        t.enabled = 1 if data.enabled else 0

    try:
        current_case_ids = json.loads(t.case_ids or "[]")
    except (TypeError, ValueError):
        current_case_ids = []
    _check_target(t.target_type, current_case_ids, t.suite_id, t.perf_group_id)

    # 改了调度参数就得重排下一次，否则按旧口径算出的 next_run_at 还挂着、用户看到它照旧那时候跑
    if any(
        v is not None
        for v in (data.mode, data.min_minutes, data.max_minutes, data.daily_time,
                  data.jitter_max_minutes)
    ):
        t.next_run_at = next_run_for(t, now=utcnow())

    await db.flush()
    await db.refresh(t)
    return {"code": 200, "message": "已保存", "data": _dump(t)}


@router.delete("/{task_id}")
async def delete_schedule(
    task_id: int,
    _: User = Depends(require_permission("exec:run")),
    db: AsyncSession = Depends(get_db),
):
    """删除定时任务。执行记录不跟着删（`last_record_id` 刻意没建外键）。"""
    t = await db.get(ScheduleTask, task_id)
    if not t:
        raise NotFoundError("定时任务不存在")
    await db.delete(t)
    return {"code": 200, "message": "已删除", "data": {"id": task_id}}


@router.post("/{task_id}/run-now")
async def run_schedule_now(
    task_id: int,
    _: User = Depends(require_permission("exec:run")),
    db: AsyncSession = Depends(get_db),
):
    """立刻按当前配置跑一遍（多浏览器则串行跑多遍），走与定时触发完全相同的路径。

    刻意**不改** `next_run_at`：这是「我现在想验一下这个配置对不对」，不该顺手把用户
    排好的时间表推走。`triggered_by` 也仍是 `schedule`——记录里要能看出这是定时任务的
    产物，而不是把它混进手动执行里。
    """
    t = await db.get(ScheduleTask, task_id)
    if not t:
        raise NotFoundError("定时任务不存在")

    t.last_run_at = utcnow()
    t.last_error = None
    try:
        outs = await run_task_once(db, t)
        apply_outcome(t, outs)
    except Exception as exc:  # noqa: BLE001
        # Discard partial execution writes, then commit the visible failure state before returning 400.
        error = f"{type(exc).__name__}: {exc}"[:2000]
        await db.rollback()
        t = await db.get(ScheduleTask, task_id)
        if t is not None:
            t.last_run_at = utcnow()
            t.last_status = "error"
            t.last_error = error
            await db.commit()
        raise BadRequestError(f"执行失败：{error}") from exc

    await db.flush()
    await db.refresh(t)
    return {
        "code": 200,
        "message": f"已执行 {len(outs)} 次",
        "data": {"task": _dump(t), "runs": outs},
    }
