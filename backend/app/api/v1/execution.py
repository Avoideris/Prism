"""测试执行 API：真实执行用例/套件 + 结果回写执行记录。

执行本体不在本模块实现：统一走 `app.services.exec_engine`（内部由
`app.runner.pytest_driver` 以真 pytest 驱动执行），与 CI 触发
（`api/v1/ci.py`）共用同一份实现，避免两条路径结果不一致。
"""
import json
import time

from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.v1.auth import get_current_user_dep
from app.core.exceptions import NotFoundError
from app.database import get_db
from app.models.execution import ExecutionRecord
from app.models.system import User
from app.services.exec_engine import build_plan, run_execution
from app.services.exec_stream import cleanup_bus, get_bus

router = APIRouter(prefix="/execution", tags=["测试执行"])


class RunRequest(BaseModel):
    """执行请求：按用例 ID 列表 或 套件 ID 执行。"""

    name: str | None = None
    case_ids: list[int] = []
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
        name=payload.name or f"执行 {len(plan.cases)} 个用例",
        triggered_by="manual",
        workers=payload.workers,
    )

    return {"code": 200, "message": "执行完成", "data": data}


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

    async def gen():
        async for frame in _stream_record_events(record_id, bus):
            yield frame
        # 若总线尚未完成、记录却已是终态（执行早结束、客户端刚连）：补一帧 done 收尾
        if not bus.done and record.status in ("passed", "failed", "error"):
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
            yield f"data: {json.dumps(done_evt, ensure_ascii=False)}\n\n"

    return StreamingResponse(
        gen(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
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
    await db.delete(r)
    return {"code": 200, "message": "已删除", "data": {"id": record_id}}
