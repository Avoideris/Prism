"""操作审计查询 API（§1.12b · PRD `OBS-01`）。

写入侧全在 `app/core/audit.py`（中间件兜底 + 端点显式标注），这里只做**读**：
分页 + 过滤，把 `audit_logs` 变成"能查的东西"。没有这一层，审计就是只写不读的表 ——
要查只能自己连库敲 SQL。

## 两个刻意的决定

**① 权限点是 `audit:view`，且不挂给任何默认角色。**
审计里全是"谁改了权限 / 谁动了哪把钥匙 / 谁在越权试探"这类信息，读它本身就是受控动作。
与 `user:manage` 同级，由管理员在角色页显式勾选。词表的唯一来源是
`frontend/src/config/permissions.ts`。

**② 这个端点**不**把自己记进审计。**
它是 GET（不在 `AUDIT_METHODS` 里），而"读审计"是只读动作。若强制记录，
每翻一页就写一行，看一次审计就把审计表刷满 —— 真正要查的操作会被自己的查看记录淹掉。
这是刻意的取舍（不是漏了），已记进任务清单 §22.5。

## 过滤参数为什么要在服务端校验取值

`outcome` / `actor_type` 传了个拼错的值时，SQL 的 `WHERE outcome = 'denyed'` 会**静默**
返回空列表 —— 用户会以为"这段时间没人越权"，而真相是"你把值拼错了"。
本仓最忌讳的就是这种静默，所以取值域外的值一律 400 并列出合法值。
"""
from datetime import datetime

from fastapi import APIRouter, Depends, Query
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.v1.auth import require_permission
from app.core.audit import ACTOR_TYPES, OUTCOMES
from app.core.exceptions import BadRequestError
from app.core.pagination import PageParams, page_params, page_payload, paginate
# 空串归一的**唯一实现**在 `app.core.query`（§1.12f 铺开时收口）：AI 计量查询
# 也要做同一件判断，两份实现会让"什么算没传"出现两套口径 —— 症状是同一个筛选框
# 在两个页面上行为不同，而且都不会报错。这里保留 `_blank_to_none` 这个名字，
# 因为 `tests/test_audit_api.py` 直接调它。
from app.core.query import blank_to_none as _blank_to_none
from app.database import get_db
from app.models.audit import AuditLog
from app.schemas.audit import AuditLogOut
from app.schemas.common import PageOut

router = APIRouter(prefix="/audit-logs", tags=["操作审计"])


def _check_vocabulary(field: str, value: str | None, allowed: frozenset[str]) -> None:
    """过滤值必须落在取值域内（见模块 docstring 最后一段）。"""
    if value is not None and value not in allowed:
        raise BadRequestError(
            f"{field} 只接受 {sorted(allowed)} 之一，收到 {value!r}"
        )


@router.get(
    "",
    response_model=PageOut[AuditLogOut],
    dependencies=[Depends(require_permission("audit:view"))],
)
async def list_audit_logs(
    params: PageParams = Depends(page_params),
    actor_type: str | None = Query(None, description="user / ci_token / record_token / anonymous / system"),
    actor_id: int | None = Query(None, description="操作者用户 id"),
    action: str | None = Query(None, description="语义动作，精确匹配（如 user.create）"),
    target_type: str | None = Query(None, description="目标资源类型"),
    target_id: str | None = Query(None, description="目标资源 id"),
    outcome: str | None = Query(None, description="success / denied / failure"),
    method: str | None = Query(None, description="HTTP 方法，精确匹配"),
    path: str | None = Query(None, description="路径子串匹配"),
    request_id: str | None = Query(None, description="按 §1.12a 的请求 id 精确取一次请求的全部审计"),
    start: datetime | None = Query(None, description="起始时间（含）。不带时区偏移时按 UTC 解释"),
    end: datetime | None = Query(None, description="结束时间（含）。同上"),
    db: AsyncSession = Depends(get_db),
):
    """按时间倒序分页返回审计。

    排序是 `created_at DESC, id DESC` —— **`id` 这个 tiebreaker 不能省**：
    同一秒内的多行若没有全序，`LIMIT/OFFSET` 翻页会重复或漏掉行
    （同一行在第二页再出现一次、另一行永远看不到）。

    过滤值里的空串一律按"没传"处理（见 `_blank_to_none`）。
    """
    # 空串归一必须在取值域校验**之前**：否则 `?outcome=` 会被当成非法值拒掉。
    actor_type = _blank_to_none(actor_type)
    action = _blank_to_none(action)
    target_type = _blank_to_none(target_type)
    target_id = _blank_to_none(target_id)
    outcome = _blank_to_none(outcome)
    method = _blank_to_none(method)
    path = _blank_to_none(path)
    request_id = _blank_to_none(request_id)

    _check_vocabulary("outcome", outcome, OUTCOMES)
    _check_vocabulary("actor_type", actor_type, ACTOR_TYPES)

    stmt = select(AuditLog)
    if actor_type is not None:
        stmt = stmt.where(AuditLog.actor_type == actor_type)
    if actor_id is not None:
        stmt = stmt.where(AuditLog.actor_id == actor_id)
    if action is not None:
        stmt = stmt.where(AuditLog.action == action)
    if target_type is not None:
        stmt = stmt.where(AuditLog.target_type == target_type)
    if target_id is not None:
        stmt = stmt.where(AuditLog.target_id == target_id)
    if outcome is not None:
        stmt = stmt.where(AuditLog.outcome == outcome)
    if method is not None:
        stmt = stmt.where(AuditLog.method == method.upper())
    if path is not None:
        # autoescape：路径里的 `_` 在 LIKE 里是通配符，不转义的话
        # `/api/v1/a_b` 会把 `/api/v1/axb` 一起捞出来。
        stmt = stmt.where(AuditLog.path.contains(path, autoescape=True))
    if request_id is not None:
        stmt = stmt.where(AuditLog.request_id == request_id)
    if start is not None:
        stmt = stmt.where(AuditLog.created_at >= start)
    if end is not None:
        stmt = stmt.where(AuditLog.created_at <= end)

    stmt = stmt.order_by(AuditLog.created_at.desc(), AuditLog.id.desc())
    rows, total = await paginate(db, stmt, params)
    return page_payload(
        [AuditLogOut.model_validate(r) for r in rows], total, params
    )
