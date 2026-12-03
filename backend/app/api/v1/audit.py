"""操作审计查询 API。

写入侧在 app/core/audit.py；这里只做读：分页 + 过滤。
- 权限点 audit:view，不挂给任何默认角色（读审计本身是受控动作），词表唯一来源 frontend/src/config/permissions.ts。
- 本端点是 GET，不把自己记进审计，否则每翻一页就写一行会把审计表刷满。
- outcome/actor_type 传拼错的值时 SQL 会静默返回空列表，故取值域外一律 400 并列出合法值。
"""
from datetime import datetime
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Query, Request
from pydantic import PositiveInt
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.v1.auth import require_permission
from app.core.audit import ACTOR_TYPES, OUTCOMES, mark_audit
from app.core.pagination import PageParams, page_params, page_payload, paginate
# 空串归一与取值域校验的唯一实现都在 app.core.query：多处读侧共用，两份实现会让口径分叉且都不报错。
# _blank_to_none 这个名字保留：tests/test_audit_api.py 直接调它
from app.core.csv_export import (
    EXPORT_FORMATS,
    csv_response,
    ensure_exportable,
    json_response,
    stamped_filename,
)
from app.core.query import blank_to_none as _blank_to_none, check_vocabulary
from app.database import get_db
from app.models.audit import AuditLog
from app.schemas.audit import AuditLogOut
from app.schemas.common import PageOut

router = APIRouter(prefix="/audit-logs", tags=["操作审计"])


def audit_filters(
    # 必须 Annotated 而不是 `= Query(...)`：后者让默认值本身变成 Query 对象，直接调端点函数（测试常这么干）会到运行时才炸、看不出根因
    actor_type: Annotated[str | None, Query(
        description="user / ci_token / record_token / anonymous / system"
    )] = None,
    actor_id: Annotated[int | None, Query(description="操作者用户 id")] = None,
    action: Annotated[str | None, Query(
        description="语义动作，精确匹配（如 user.create）"
    )] = None,
    target_type: Annotated[str | None, Query(description="目标资源类型")] = None,
    target_id: Annotated[str | None, Query(description="目标资源 id")] = None,
    outcome: Annotated[str | None, Query(description="success / denied / failure")] = None,
    method: Annotated[str | None, Query(description="HTTP 方法，精确匹配")] = None,
    path: Annotated[str | None, Query(description="路径子串匹配")] = None,
    request_id: Annotated[str | None, Query(
        description="按 §1.12a 的请求 id 精确取一次请求的全部审计"
    )] = None,
    start: Annotated[datetime | None, Query(
        description="起始时间（含）。不带时区偏移时按 UTC 解释"
    )] = None,
    end: Annotated[datetime | None, Query(description="结束时间（含）。同上")] = None,
) -> dict[str, Any]:
    """审计的过滤参数 —— **列表与导出共用这一份**。

    各写一遍的症状：**导出出来的行与列表筛出来的行不一致**，而两边都不会报错。
    导出给合规看的正是这个集合，所以必须同源。

    空串归一必须排在取值域校验**之前**：否则 `?outcome=` 会被当成非法值拒掉。
    """
    actor_type = _blank_to_none(actor_type)
    action = _blank_to_none(action)
    target_type = _blank_to_none(target_type)
    target_id = _blank_to_none(target_id)
    outcome = _blank_to_none(outcome)
    method = _blank_to_none(method)
    path = _blank_to_none(path)
    request_id = _blank_to_none(request_id)

    check_vocabulary("outcome", outcome, OUTCOMES)
    check_vocabulary("actor_type", actor_type, ACTOR_TYPES)

    return {
        "actor_type": actor_type,
        "actor_id": actor_id,
        "action": action,
        "target_type": target_type,
        "target_id": target_id,
        "outcome": outcome,
        "method": method,
        "path": path,
        "request_id": request_id,
        "start": start,
        "end": end,
    }


def _build_stmt(f: dict[str, Any]):
    """把过滤条件翻成 `select(AuditLog)` 语句（**不含**排序与分页）。"""
    stmt = select(AuditLog)
    if f["actor_type"] is not None:
        stmt = stmt.where(AuditLog.actor_type == f["actor_type"])
    if f["actor_id"] is not None:
        stmt = stmt.where(AuditLog.actor_id == f["actor_id"])
    if f["action"] is not None:
        stmt = stmt.where(AuditLog.action == f["action"])
    if f["target_type"] is not None:
        stmt = stmt.where(AuditLog.target_type == f["target_type"])
    if f["target_id"] is not None:
        stmt = stmt.where(AuditLog.target_id == f["target_id"])
    if f["outcome"] is not None:
        stmt = stmt.where(AuditLog.outcome == f["outcome"])
    if f["method"] is not None:
        stmt = stmt.where(AuditLog.method == f["method"].upper())
    if f["path"] is not None:
        # autoescape：路径里的 _ 在 LIKE 里是通配符，不转义会把 /api/v1/axb 一起捞出来
        stmt = stmt.where(AuditLog.path.contains(f["path"], autoescape=True))
    if f["request_id"] is not None:
        stmt = stmt.where(AuditLog.request_id == f["request_id"])
    if f["start"] is not None:
        stmt = stmt.where(AuditLog.created_at >= f["start"])
    if f["end"] is not None:
        stmt = stmt.where(AuditLog.created_at <= f["end"])
    return stmt


#: CSV 表头。与 AuditLogOut 的字段一一对应，顺序也照它（导出文件给人看，列序变了要重新认表）
AUDIT_CSV_HEADER = [
    "id", "时间", "请求id", "链路id", "操作者类型", "操作者id", "操作者",
    "动作", "目标类型", "目标id", "方法", "路径", "状态码", "结果",
    "摘要", "明细", "来源ip", "user_agent", "耗时ms",
]

#: JSON 导出的键（与 _csv_row 的列同序等长；中文表头不能当机读键）。tests/test_export_csv.py 有等长守卫
AUDIT_JSON_KEYS = [
    "id", "created_at", "request_id", "trace_id", "actor_type", "actor_id",
    "actor_name", "action", "target_type", "target_id", "method", "path",
    "status_code", "outcome", "summary", "detail", "ip", "user_agent",
    "duration_ms",
]


def _csv_row(r: AuditLog) -> list[Any]:
    return [
        r.id, r.created_at, r.request_id, r.trace_id, r.actor_type, r.actor_id,
        r.actor_name, r.action, r.target_type, r.target_id, r.method, r.path,
        r.status_code, r.outcome, r.summary, r.detail, r.ip, r.user_agent,
        r.duration_ms,
    ]


@router.get(
    "/export",
    dependencies=[Depends(require_permission("audit:view"))],
)
async def export_audit_logs(
    request: Request,
    f: dict[str, Any] = Depends(audit_filters),
    ids: Annotated[list[PositiveInt] | None, Query(description="仅导出所选审计记录 ID，可重复传入")] = None,
    format: Annotated[str, Query(description="导出格式：csv（默认）/ json")] = "csv",
    db: AsyncSession = Depends(get_db),
):
    """把**当前筛选下的全部**审计导出成 CSV 或 JSON（`?format=`，§1.12h）。

    三个与列表端点刻意的差别：

    1. **不分页**：合规要看的是全部匹配行，不是当前页 —— 这也是导出必须做在
       服务端的原因（前端只能拿到一页）。
    2. **有上限，且超限响亮报错**：审计表只增不减，不带筛选导出会拉全表。
       超过 `EXPORT_MAX_ROWS` 直接 400 并报出"匹配 N 条、上限 M 条"，
       **绝不静默截断**（少给的那部分不会以任何形式告诉你）。
    3. **权限点与列表相同**（`audit:view`）：导出是"读审计"的另一种形式，
       不该另立一个点 —— 能看的人本来就能把看到的抄下来。

    排序与列表一致（`created_at DESC, id DESC`）：导出文件的第一行就是最新的那条。
    """
    fmt = _blank_to_none(format) or "csv"
    check_vocabulary("format", fmt, EXPORT_FORMATS)
    stmt = _build_stmt(f)
    if ids is not None:
        stmt = stmt.where(AuditLog.id.in_(ids))
    total = await db.scalar(select(func.count()).select_from(stmt.subquery())) or 0
    # 导出是敏感的读（一次拿走当前筛选下全部），显式标注让中间件强制留痕（GET 默认不记）。标在 ensure_exportable 之前，超限被 400 拒的尝试同样留痕
    mark_audit(
        request,
        action="audit.export",
        target_type="audit_log",
        summary=f"导出审计日志 {total} 条",
        detail={"rows": total, "filters": f, "format": fmt, "ids": ids},
    )
    ensure_exportable(total, what="审计记录")

    rows = (
        await db.execute(stmt.order_by(AuditLog.created_at.desc(), AuditLog.id.desc()))
    ).scalars().all()
    if fmt == "json":
        return json_response(
            stamped_filename("audit-logs", ext="json"),
            AUDIT_JSON_KEYS,
            (_csv_row(r) for r in rows),
        )
    return csv_response(
        stamped_filename("audit-logs"), AUDIT_CSV_HEADER, (_csv_row(r) for r in rows)
    )


@router.get(
    "",
    response_model=PageOut[AuditLogOut],
    dependencies=[Depends(require_permission("audit:view"))],
)
async def list_audit_logs(
    params: PageParams = Depends(page_params),
    f: dict[str, Any] = Depends(audit_filters),
    db: AsyncSession = Depends(get_db),
):
    """按时间倒序分页返回审计。

    排序是 `created_at DESC, id DESC` —— **`id` 这个 tiebreaker 不能省**：
    同一秒内的多行若没有全序，`LIMIT/OFFSET` 翻页会重复或漏掉行
    （同一行在第二页再出现一次、另一行永远看不到）。

    过滤值里的空串一律按"没传"处理（见 `_blank_to_none`），过滤条件与
    `/audit-logs/export` **同源**（同一个 `audit_filters` 依赖）。
    """
    stmt = _build_stmt(f).order_by(AuditLog.created_at.desc(), AuditLog.id.desc())
    rows, total = await paginate(db, stmt, params)
    return page_payload(
        [AuditLogOut.model_validate(r) for r in rows], total, params
    )
