"""测试执行 API：真实执行用例/套件 + 结果回写执行记录。

执行本体不在本模块实现：统一走 `app.services.exec_engine`（内部由
`app.runner.pytest_driver` 以真 pytest 驱动执行），与 CI 触发
（`api/v1/ci.py`）共用同一份实现，避免两条路径结果不一致。
"""
import asyncio
import json
import time

from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.v1.auth import get_current_user_dep
from app.core.exceptions import NotFoundError
from app.core.sse import SSE_HEADERS
from app.database import get_db
from app.models.execution import ExecutionRecord
from app.models.system import User
from app.services.exec_engine import build_plan, create_record, run_execution
from app.services.exec_stream import cleanup_bus, get_bus
from app.services.html_report import purge_report as purge_html_report
from app.services.allure import purge_report as purge_allure_report
from app.services.record_purge import purge_record_side_effects

router = APIRouter(prefix="/execution", tags=["测试执行"])


class RunRequest(BaseModel):
    """执行请求：按用例 ID 列表 或 套件 ID 执行。"""

    name: str | None = None
    case_ids: list[int] = Field(default_factory=list)
    suite_id: int | None = None
    env_id: int | None = None
    workers: int = Field(default=1, ge=1, le=16)


@router.get("/records")
async def list_records(
    limit: int = 50,
    _: User = Depends(get_current_user_dep),
    db: AsyncSession = Depends(get_db),
):
    """执行记录列表。"""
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
                "skipped": r.skipped,
                "duration_ms": r.duration_ms,
                "triggered_by": r.triggered_by,
                # HTML 报告（§3.14）：URL + 来源（xhtml=真 pytest-xhtml / builtin=平台自绘）
                "report_html": r.report_html,
                "report_html_kind": r.report_html_kind,
                "created_at": r.created_at.isoformat() if r.created_at else None,
            }
            for r in records
        ],
    }


@router.get("/records/{record_id}")
async def get_record_detail(
    record_id: int,
    _: User = Depends(get_current_user_dep),
    db: AsyncSession = Depends(get_db),
):
    """执行记录详情（含每条用例结果）。"""
    r = await db.get(ExecutionRecord, record_id)
    if not r:
        raise NotFoundError("执行记录不存在")
    detail = []
    if r.logs:
        try:
            detail = json.loads(r.logs)
        except Exception:  # noqa: BLE001
            detail = []
    # 计划期提示（参数化展开、夹具装载）。存的是 JSON 数组文本；老记录该列为空，
    # 回空数组即可——前端那块提示区本身就是"有才渲染"。
    notes: list = []
    if r.notes:
        try:
            parsed = json.loads(r.notes)
            notes = parsed if isinstance(parsed, list) else []
        except Exception:  # noqa: BLE001
            notes = []
    return {
        "code": 200,
        "message": "success",
        "data": {
            "id": r.id,
            "name": r.name,
            "status": r.status,
            "total": r.total,
            "passed": r.passed,
            "failed": r.failed,
            "skipped": r.skipped,
            "duration_ms": r.duration_ms,
            "report_html": r.report_html,
            "report_html_kind": r.report_html_kind,
            "notes": notes,
            "results": detail,
        },
    }


@router.post("/run")
async def run_tests(
    payload: RunRequest,
    current: User = Depends(get_current_user_dep),
    db: AsyncSession = Depends(get_db),
):
    """真实执行用例或套件，回写执行记录。

    执行本体交给 exec_engine（真 pytest 驱动），本端点只负责解析请求与包装响应。
    执行是同步阻塞的（本地开发无 Celery），engine 内部用线程池避免阻塞事件循环；
    前端可经 /execution/records/{id}/stream 实时看逐条进度。
    """
    plan = await build_plan(
        db,
        case_ids=payload.case_ids,
        suite_id=payload.suite_id,
        env_id=payload.env_id,
    )

    data = await run_execution(
        db,
        plan=plan,
        # 默认记录名按**执行项**数算：参数化的一条用例摊成 N 行就是 N 项
        name=payload.name or f"执行 {len(plan.items)} 个用例",
        triggered_by="manual",
        workers=payload.workers,
        # 站内通知的归属人：手动执行只通知点"执行"的这个人。
        # execution_records 表不记触发人，所以只能在这里顺参数传。
        user_id=current.id,
    )

    return {"code": 200, "message": "执行完成", "data": data}


async def _run_in_background(
    record_id: int,
    plan_args: dict,
    name: str,
    workers: int,
    user_id: int,
) -> None:
    """在后台把一次执行跑完。**必须自己开会话**：请求那个会话随响应一起关了。

    计划在这里重建而不是从请求里带过来：ExecPlan 里挂着从请求会话查出来的 ORM 对象，
    会话一关它们就是过期实例，后台再读属性会抛 DetachedInstanceError。重建一次的代价
    远小于让这条路径偶发炸在半途。

    ``except`` 那一段是 SSE 不会永远挂着的**唯一**防线：``finalize`` 是发 done 事件的
    地方，跑不到它的话总线永远收不到终止帧，前端的日志面板就一直转圈。所以异常必须
    自己把记录落成 error 再补一帧 done。
    """
    from app.database import async_session_maker

    async with async_session_maker() as db:
        try:
            plan = await build_plan(db, **plan_args)
            record = await db.get(ExecutionRecord, record_id)
            await run_execution(
                db,
                plan=plan,
                name=name,
                triggered_by="manual",
                record=record,
                workers=workers,
                user_id=user_id,
            )
            await db.commit()
        except Exception as exc:  # noqa: BLE001
            await db.rollback()
            record = await db.get(ExecutionRecord, record_id)
            if record is not None:
                record.status = "error"
                record.notes = json.dumps([f"执行未能启动或中途异常：{exc}"], ensure_ascii=False)
                await db.commit()
            get_bus(record_id).complete(
                {
                    "ts": time.time(),
                    "event": "done",
                    "record_id": record_id,
                    "status": "error",
                    "error": str(exc),
                }
            )
            # flush=True：stdout 重定向到文件时是块缓冲，不 flush 运维看不到这行
            print(f"[warn] async execution {record_id} failed: {exc}", flush=True)


@router.post("/run-async")
async def run_tests_async(
    payload: RunRequest,
    current: User = Depends(get_current_user_dep),
    db: AsyncSession = Depends(get_db),
):
    """建好执行记录就立刻返回 record_id，执行本身丢到后台跑。

    **为什么需要这个端点**：`POST /run` 是同步的，要等整场执行跑完才返回 record_id ——
    等前端拿到 id 时活已经干完了，此时再连 `/records/{id}/stream` 只能看到一帧 done。
    这就是实时日志面板一直接不上的原因（前端那边留着「不再打开会无限等待的 SSE 日志」
    的注释）。

    `POST /run` 原样保留：CI 触发与「等结果再展示」的调用方都还依赖它的同步语义，
    这里不去改它的行为。
    """
    plan_args = {
        "case_ids": payload.case_ids,
        "suite_id": payload.suite_id,
        "env_id": payload.env_id,
    }
    # 先按请求会话建一次计划：参数不合法（用例不存在/套件为空）要当场 4xx 报出来，
    # 而不是回一个 record_id 让用户去日志面板里等一个必然失败的结果。
    plan = await build_plan(db, **plan_args)
    name = payload.name or f"执行 {len(plan.items)} 个用例"
    record = await create_record(db, plan, name=name, triggered_by="manual")
    await db.commit()

    # 先把 started 事件放进总线，客户端稍后才连也能从历史里补看开头。
    get_bus(record.id).publish(
        {
            "ts": time.time(),
            "event": "accepted",
            "record_id": record.id,
            "total": len(plan.items),
        }
    )

    asyncio.create_task(
        _run_in_background(record.id, plan_args, name, payload.workers, current.id)
    )

    return {
        "code": 200,
        "message": "已开始执行",
        "data": {"record_id": record.id, "total": len(plan.items), "status": "running"},
    }



async def _stream_record_events(record_id: int, bus):
    """吞一个 SSE 总线：先回放历史，再跟实时，直到 done。"""
    import asyncio

    queue: asyncio.Queue[str] = asyncio.Queue(maxsize=1024)
    await bus.subscribe(queue)
    try:
        while True:
            frame = await queue.get()
            yield frame + "\n\n"
            # 命中 done 事件则结束订阅
            try:
                evt = json.loads(frame[len("data:"):].strip())
                if evt.get("event") == "done":
                    break
            except Exception:  # noqa: BLE001
                continue
    finally:
        bus.unsubscribe(queue)
        # 最后一个订阅者退场且总线已完成 → 回收，否则 _buses 只增不减长跑会涨内存
        cleanup_bus(record_id)


@router.get("/records/{record_id}/stream")
async def stream_record(
    record_id: int,
    _: User = Depends(get_current_user_dep),
    db: AsyncSession = Depends(get_db),
):
    """执行记录实时日志流（SSE）——逐条进度 + 完成事件。

    架构文档「SSE 推送执行日志」落地。本地 SQLite 降级方案用进程内总线，
    生产可换 Redis pub/sub（仅替换 app.services.exec_stream 实现）。
    """
    record = await db.get(ExecutionRecord, record_id)
    if not record:
        raise NotFoundError("执行记录不存在")

    bus = get_bus(record_id)
    from fastapi.responses import StreamingResponse

    def terminal_frame() -> str:
        done_evt = {
            "ts": time.time(),
            "event": "done",
            "record_id": record_id,
            "status": record.status,
            "total": record.total,
            "passed": record.passed,
            "failed": record.failed,
            "skipped": record.skipped,
            "duration_ms": record.duration_ms,
        }
        return f"data: {json.dumps(done_evt, ensure_ascii=False)}\n\n"

    # A process restart or a completed CI run can leave no in-memory bus. Return
    # a deterministic final event instead of waiting on an empty queue forever.
    if record.status in ("passed", "failed", "error") and not bus.done:
        async def terminal_gen():
            yield terminal_frame()

        return StreamingResponse(
            terminal_gen(),
            media_type="text/event-stream",
            headers=SSE_HEADERS,
        )

    async def gen():
        async for frame in _stream_record_events(record_id, bus):
            yield frame
        # 若总线尚未完成、记录却已是终态（执行早结束、客户端刚连）：补一帧 done 收尾
        if not bus.done and record.status in ("passed", "failed", "error"):
            yield terminal_frame()

    return StreamingResponse(
        gen(),
        media_type="text/event-stream",
        headers=SSE_HEADERS,
    )


@router.delete("/records/{record_id}")
async def delete_record(
    record_id: int,
    _: User = Depends(get_current_user_dep),
    db: AsyncSession = Depends(get_db),
):
    """删除执行记录。"""
    r = await db.get(ExecutionRecord, record_id)
    if not r:
        raise NotFoundError("执行记录不存在")
    # 附属物必须在删行**之前**清：logs 里才有截图路径，行删了就无从查起。
    purged = await purge_record_side_effects(db, r)
    await db.delete(r)
    # 报告是记录的附属产物，记录没了就别把目录留成孤儿（reports_output 不进 git，但本机会
    # 越攒越多，且 record id 在 SQLite 里会复用，留着还会串到新记录上）。两支报告目录都要清：
    purge_html_report(record_id)    # html/record-N 整棵（含 report.html / native.html）
    purge_allure_report(record_id)  # allure/record-N 整棵（含 pytest-results）——补上历史只清 HTML 的缺口
    return {"code": 200, "message": "已删除", "data": {"id": record_id, "purged": purged}}
