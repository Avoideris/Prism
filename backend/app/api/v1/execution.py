"""测试执行 API：真实执行用例/套件 + 结果回写执行记录。

执行本体不在本模块实现：统一走 `app.services.exec_engine`（内部由
`app.runner.pytest_driver` 以真 pytest 驱动执行），与 CI 触发
（`api/v1/ci.py`）共用同一份实现，避免两条路径结果不一致。
"""
import asyncio
import json
import re
import time
from pathlib import Path
from urllib.parse import unquote, urlsplit
from datetime import datetime
from typing import Annotated

from fastapi import APIRouter, Depends, Query, Request, Response
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.v1.auth import require_permission
from app.config import settings
from app.core.audit import mark_audit
from app.core.exceptions import NotFoundError
from app.core.csv_export import (
    EXPORT_FORMATS,
    csv_response,
    ensure_exportable,
    json_response,
    stamped_filename,
)
from app.core.exec_vocab import EXEC_STATUSES, EXEC_TARGET_TYPES, EXEC_TRIGGERED_BY
from app.core.pagination import PageParams, page_params, page_payload, paginate
from app.core.query import blank_to_none, check_vocabulary
from app.core.sse import SSE_HEADERS
from app.database import get_db
from app.models.execution import ExecutionRecord
from app.models.system import User
from app.schemas.common import PageOut
from app.schemas.execution import ExecRecordOut
from app.services import exec_queue
from app.services.exec_engine import build_plan, create_record, run_execution
from app.services.exec_stream import cleanup_bus, get_bus
from app.services.html_report import HTML_MOUNT, HTML_ROOT, purge_report as purge_html_report
from app.services.report_detail import inline_legacy_screenshot_urls
from app.services.allure import purge_report as purge_allure_report
from app.services.record_purge import purge_record_side_effects
from app.services.html_report import HTML_MOUNT, HTML_ROOT, purge_report as purge_html_report
from app.services.report_detail import inline_legacy_screenshot_urls
from app.services.allure import purge_report as purge_allure_report
from app.services.record_purge import purge_record_side_effects

MAX_REPORT_HTML_BYTES = 64 * 1024 * 1024
_SCREENSHOT_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]*\.png\Z")

router = APIRouter(prefix="/execution", tags=["测试执行"])


@router.get("/screenshots/{filename}")
async def get_ui_screenshot(
    filename: str,
    _: User = Depends(require_permission("exec:view")),
):
    """读取单张执行截图；旧记录和新记录都只按文件名解析到截图目录。"""
    if not _SCREENSHOT_NAME.fullmatch(filename):
        raise NotFoundError("截图不存在")
    root = Path(settings.UPLOAD_DIR, "ui-screenshots").resolve()
    target = (root / filename).resolve()
    if target.parent != root or not target.is_file():
        raise NotFoundError("截图不存在")
    return FileResponse(
        target,
        media_type="image/png",
        headers={
            "Content-Disposition": f'inline; filename="{filename}"',
            "Cache-Control": "private, no-store",
            "X-Content-Type-Options": "nosniff",
        },
    )


@router.get("/report-html")
async def get_report_html(
    path: str = Query(..., max_length=2048),
    _: User = Depends(require_permission("exec:view")),
):
    """授权读取HTML报告，并把历史截图URL转换为限额内的内嵌图片。"""
    parsed = urlsplit(path)
    prefix = HTML_MOUNT.rstrip("/") + "/"
    if parsed.scheme or parsed.netloc or parsed.query or parsed.fragment:
        raise NotFoundError("报告不存在")
    report_path = unquote(parsed.path)
    if not report_path.startswith(prefix):
        raise NotFoundError("报告不存在")
    relative = report_path[len(prefix):]
    if not relative or any(part in {"", ".", ".."} for part in relative.split("/")):
        raise NotFoundError("报告不存在")
    root = Path(HTML_ROOT).resolve()
    target = (root / relative).resolve()
    if not target.is_relative_to(root) or not target.is_file() or target.suffix.lower() not in {".html", ".htm"}:
        raise NotFoundError("报告不存在")
    if target.stat().st_size > MAX_REPORT_HTML_BYTES:
        raise NotFoundError("报告文件超过在线预览上限")
    html = target.read_text(encoding="utf-8", errors="replace")
    html = inline_legacy_screenshot_urls(
        html, settings.UPLOAD_DIR, settings.UPLOAD_PUBLIC_PREFIX
    )
    return Response(
        content=html,
        media_type="text/html",
        headers={"Cache-Control": "private, no-store", "X-Content-Type-Options": "nosniff"},
    )


class RunRequest(BaseModel):
    """执行请求：按用例 ID 列表 或 套件 ID 执行。"""

    name: str | None = None
    case_ids: list[int] = Field(default_factory=list)
    suite_id: int | None = None
    env_id: int | None = None
    workers: int = Field(default=1, ge=1, le=16)


def record_filters(
    # 必须 Annotated：`= Query(...)` 的默认值是 Query 对象，直接调端点函数会到运行时才炸、看不出根因
    status: Annotated[str | None, Query(
        description="pending / queued / running / passed / failed / error"
    )] = None,
    target_type: Annotated[str | None, Query(description="case / suite")] = None,
    triggered_by: Annotated[str | None, Query(description="manual / ci / schedule")] = None,
    name: Annotated[str | None, Query(
        description="记录名子串匹配（转义 LIKE 通配符）"
    )] = None,
    start: Annotated[datetime | None, Query(
        description="起始时间（含）。不带时区偏移时按 UTC 解释"
    )] = None,
    end: Annotated[datetime | None, Query(description="结束时间（含）。同上")] = None,
) -> dict:
    """执行记录的过滤参数 —— **列表与导出共用这一份**（§1.12h）。

    各写一遍的症状：**导出出来的行与列表筛出来的行不一致，而两边都不报错**。

    空串归一排在取值域校验**之前**：否则 `?status=` 会被当成非法值拒掉。
    """
    status = blank_to_none(status)
    target_type = blank_to_none(target_type)
    triggered_by = blank_to_none(triggered_by)
    name = blank_to_none(name)

    check_vocabulary("status", status, EXEC_STATUSES)
    check_vocabulary("target_type", target_type, EXEC_TARGET_TYPES)
    check_vocabulary("triggered_by", triggered_by, EXEC_TRIGGERED_BY)

    return {
        "status": status,
        "target_type": target_type,
        "triggered_by": triggered_by,
        "name": name,
        "start": start,
        "end": end,
    }


def _build_records_stmt(f: dict):
    """把过滤条件翻成 `select(ExecutionRecord)` 语句（**不含**排序与分页）。"""
    stmt = select(ExecutionRecord)
    if f["status"] is not None:
        stmt = stmt.where(ExecutionRecord.status == f["status"])
    if f["target_type"] is not None:
        stmt = stmt.where(ExecutionRecord.target_type == f["target_type"])
    if f["triggered_by"] is not None:
        stmt = stmt.where(ExecutionRecord.triggered_by == f["triggered_by"])
    if f["name"] is not None:
        # autoescape：记录名里的 _ 在 LIKE 里是通配符，不转义会把"登录X用例"一起捞出来
        stmt = stmt.where(ExecutionRecord.name.contains(f["name"], autoescape=True))
    if f["start"] is not None:
        stmt = stmt.where(ExecutionRecord.created_at >= f["start"])
    if f["end"] is not None:
        stmt = stmt.where(ExecutionRecord.created_at <= f["end"])
    return stmt


#: CSV 表头。与 ExecRecordOut 的字段一一对应，顺序也照它。
RECORDS_CSV_HEADER = [
    "id", "名称", "目标类型", "状态", "总数", "通过", "失败", "跳过",
    "耗时ms", "触发方式", "重试次数", "报告HTML", "报告形态", "创建时间",
]

#: JSON 导出的键（与 _record_csv_row 的列同序等长；中文表头不能当机读键）
RECORDS_JSON_KEYS = [
    "id", "name", "target_type", "status", "total", "passed", "failed", "skipped",
    "duration_ms", "triggered_by", "attempts", "report_html", "report_html_kind",
    "created_at",
]


def _record_csv_row(r: ExecutionRecord) -> list:
    return [
        r.id, r.name, r.target_type, r.status, r.total, r.passed, r.failed, r.skipped,
        r.duration_ms, r.triggered_by, r.attempts or 0, r.report_html,
        r.report_html_kind, r.created_at,
    ]


@router.get("/records", response_model=PageOut[ExecRecordOut])
async def list_records(
    params: PageParams = Depends(page_params),
    f: dict = Depends(record_filters),
    _: User = Depends(require_permission("exec:view")),
    db: AsyncSession = Depends(get_db),
):
    """执行记录列表（分页 + 过滤）。

    统一走 core/pagination：请求 page/page_size，响应带 total/pages。
    status/target_type/triggered_by 三个封闭集合走 check_vocabulary（域外 400），取值域唯一来源 core/exec_vocab.py；
    name 为开放子串匹配不校验。空串按"没传"处理，归一排在取值域校验之前。
    排序 id DESC：主键单调递增即全序，无需 created_at tiebreaker。
    """
    stmt = _build_records_stmt(f).order_by(ExecutionRecord.id.desc())
    rows, total = await paginate(db, stmt, params)
    return page_payload(
        [
            ExecRecordOut(
                id=r.id,
                name=r.name,
                target_type=r.target_type,
                status=r.status,
                total=r.total,
                passed=r.passed,
                failed=r.failed,
                skipped=r.skipped,
                duration_ms=r.duration_ms,
                triggered_by=r.triggered_by,
                attempts=r.attempts or 0,
                report_html=r.report_html,
                report_html_kind=r.report_html_kind,
                created_at=r.created_at.isoformat() if r.created_at else None,
            )
            for r in rows
        ],
        total,
        params,
    )


@router.get("/records/export")
async def export_records(
    request: Request,
    f: dict = Depends(record_filters),
    format: Annotated[str, Query(description="导出格式：csv（默认）/ json")] = "csv",
    _: User = Depends(require_permission("exec:view")),
    db: AsyncSession = Depends(get_db),
):
    """把**当前筛选下的全部**执行记录导出成 CSV 或 JSON（`?format=`，§1.12h）。

    > **这条路由必须声明在 `/records/{record_id}` 之前**：FastAPI 按声明顺序匹配，
    > 反过来的话 `/records/export` 会被动态段吃掉（`export` 转不成 int → 422），
    > 而报错是"参数不合法"，看不出是**顺序**问题。`tests/test_export_csv.py`
    > 有一条守卫钉这个顺序。

    与列表端点的差别只有三点（与审计 / 用量的导出端点完全同构）：
    **不分页**（要全部匹配行）、**有上限且超限响亮报错**（绝不静默截断）、
    **权限点与列表相同**（`exec:view`）。
    """
    fmt = blank_to_none(format) or "csv"
    check_vocabulary("format", fmt, EXPORT_FORMATS)
    stmt = _build_records_stmt(f)
    total = await db.scalar(select(func.count()).select_from(stmt.subquery())) or 0
    # 敏感的读：显式标注强制留痕（GET 默认不记）。标在 ensure_exportable 之前，超限被 400 拒的尝试同样留痕
    mark_audit(
        request,
        action="execution.export",
        target_type="execution_record",
        summary=f"导出执行记录 {total} 条",
        detail={"rows": total, "filters": f, "format": fmt},
    )
    ensure_exportable(total, what="执行记录")

    rows = (
        await db.execute(stmt.order_by(ExecutionRecord.id.desc()))
    ).scalars().all()
    if fmt == "json":
        return json_response(
            stamped_filename("exec-records", ext="json"),
            RECORDS_JSON_KEYS,
            (_record_csv_row(r) for r in rows),
        )
    return csv_response(
        stamped_filename("exec-records"), RECORDS_CSV_HEADER,
        (_record_csv_row(r) for r in rows),
    )


@router.get("/records/{record_id}")
async def get_record_detail(
    record_id: int,
    _: User = Depends(require_permission("exec:view")),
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
    # 计划期提示（参数化展开、夹具装载），JSON 数组文本；老记录该列为空时回空数组即可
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
            # 队列信息。error 必须给：基础设施失败时 finalize 没跑、notes 为空，真正原因（进程重启/连库失败）只在 error 里
            "attempts": r.attempts or 0,
            "workers": r.workers or 1,
            "error": r.error,
            "results": detail,
        },
    }


@router.post("/run")
async def run_tests(
    payload: RunRequest,
    current: User = Depends(require_permission("exec:run")),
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
        # 站内通知归属人：手动执行只通知点"执行"的人。execution_records 不记触发人，只能在这里顺参数传
        user_id=current.id,
    )

    return {"code": 200, "message": "执行完成", "data": data}


@router.post("/run-async")
async def run_tests_async(
    payload: RunRequest,
    current: User = Depends(require_permission("exec:run")),
    db: AsyncSession = Depends(get_db),
):
    """建好执行记录就立刻返回 record_id，执行本身交给**持久化队列**（§1.3）。

    **为什么需要这个端点**：`POST /run` 是同步的，要等整场执行跑完才返回 record_id ——
    等前端拿到 id 时活已经干完了，此时再连 `/records/{id}/stream` 只能看到一帧 done。
    这就是实时日志面板一直接不上的原因（前端那边留着「不再打开会无限等待的 SSE 日志」
    的注释）。

    **为什么是队列而不是 `asyncio.create_task`**：后者是单进程内存态——进程一重启，
    任务连同"还没跑的任务"一起消失，记录永远停在 running、SSE 面板一直转圈、通知永远
    不发。现在任务落库（`status=queued` + `plan_args` + `workers` + `run_user_id`），
    由 `services/exec_queue` 的常驻消费循环认领，进程重启后由启动恢复重新排队。
    入队在这里、认领在别处，是"任务不再依赖进程内存"的全部含义——所以这里**不**再
    `create_task`。

    `POST /run` 原样保留：CI 触发与「等结果再展示」的调用方都还依赖它的同步语义，
    这里不去改它的行为。
    """
    plan_args = {
        "case_ids": payload.case_ids,
        "suite_id": payload.suite_id,
        "env_id": payload.env_id,
    }
    # 先按请求会话建一次计划：参数不合法（用例不存在/套件为空）当场 4xx，而不是回 record_id 让用户等一个必然失败的结果
    plan = await build_plan(db, **plan_args)
    name = payload.name or f"执行 {len(plan.items)} 个用例"
    record = await create_record(db, plan, name=name, triggered_by="manual", status="queued")
    await exec_queue.enqueue(
        db, record, plan_args=plan_args, workers=payload.workers, user_id=current.id
    )
    await db.commit()

    # 先把 accepted 事件放进总线，客户端稍后才连也能从历史里补看开头。
    get_bus(record.id).publish(
        {
            "ts": time.time(),
            "event": "accepted",
            "record_id": record.id,
            "total": len(plan.items),
        }
    )

    if not exec_queue.queue_enabled():
        # 队列关掉时的退路：任务已落库（queued）但无消费循环去领，就地起后台任务，否则永远停在 queued
        asyncio.create_task(exec_queue.run_detached(record.id))

    return {
        "code": 200,
        "message": "已进入执行队列",
        "data": {"record_id": record.id, "total": len(plan.items), "status": "queued"},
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
    _: User = Depends(require_permission("exec:view")),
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
    _: User = Depends(require_permission("exec:run")),
    db: AsyncSession = Depends(get_db),
):
    """删除执行记录。"""
    r = await db.get(ExecutionRecord, record_id)
    if not r:
        raise NotFoundError("执行记录不存在")
    # 附属物必须在删行**之前**清：logs 里才有截图路径，行删了就无从查起。
    purged = await purge_record_side_effects(db, r)
    await db.delete(r)
    # 报告是记录的附属产物，记录没了别把目录留成孤儿（本机越攒越多，且 SQLite 复用 record id 会串到新记录）。两支报告目录都要清：
    purge_html_report(record_id)    # html/record-N 整棵（含 report.html / native.html）
    purge_allure_report(record_id)  # allure/record-N 整棵（含 pytest-results）——补上历史只清 HTML 的缺口
    return {"code": 200, "message": "已删除", "data": {"id": record_id, "purged": purged}}
