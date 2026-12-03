"""AI 调用计量查询 API（读侧）。

写入侧在 api/v1/ai/_shared.py::_record_usage；这里只做读：跨会话的分页 + 过滤 + 汇总。
几个刻意的决定：
- 权限点 ai:usage（兼容期双认 ai:manage）。
- NULL 就是 NULL 绝不当 0：total_tokens 为 NULL 分"没连上模型"与"连上但上游没回 usage（计量有洞，靠 usage_note 标注）"两种，端点原样返回 None，汇总分开计数（gap_rows 只数 usage_note 非空）。
- 只统计 assistant 行（写用量的只有它们）。
过滤值里的空串一律按"没传"处理，归一实现在 app.core.query。
"""
from datetime import datetime
from typing import Annotated

from fastapi import APIRouter, Depends, Query, Request
from pydantic import BaseModel, ConfigDict
from sqlalchemy import case, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.v1.auth import require_permission
from app.core.audit import mark_audit
from app.core.csv_export import (
    EXPORT_FORMATS,
    csv_response,
    ensure_exportable,
    json_response,
    stamped_filename,
)
from app.core.pagination import PageParams, page_params, page_payload, paginate
from app.core.query import blank_to_none, check_vocabulary
from app.database import get_db
from app.models.ai import ChatMessage, LLMConfig
from app.schemas.common import PageOut

router = APIRouter()

__all__ = [
    "ChatUsageByModel",
    "ChatUsageByProvider",
    "ChatUsageOut",
    "ChatUsageSummaryOut",
    "DailyUsageOut",
    "list_ai_usage",
    "summarize_ai_usage",
]


# ==================== 响应模型 ====================
class ChatUsageOut(BaseModel):
    """一条 assistant 消息的计量行。

    所有 token 字段都是 `int | None` —— **`None` 是有意义的值**（见模块 docstring ②），
    不是"忘了填"。前端必须把 `None` 显示成「—」而不是 0。
    """

    model_config = ConfigDict(from_attributes=True)

    id: int
    created_at: datetime
    # ondelete=SET NULL：删会话时置空，所以这一列可以是 None。
    session_id: int | None = None
    # 这一轮**真正答话**的供应商/模型。`None` = 没有任何配置连上（正文是降级文案）。
    provider: str | None = None
    model: str | None = None
    prompt_tokens: int | None = None
    completion_tokens: int | None = None
    total_tokens: int | None = None
    # 「计量有洞」的唯一可查性来源。非空 = 连上了但没拿到用量。
    usage_note: str | None = None
    duration_ms: int | None = None


class ChatUsageByProvider(BaseModel):
    """按供应商分组的汇总 —— 用来回答"哪家在漏计量"。"""

    provider: str | None = None
    rows: int
    total_tokens: int
    gap_rows: int


class ChatUsageByModel(BaseModel):
    """按（供应商, 模型）分组的汇总 —— 回答"哪个模型吃掉最多 token"。

    `model=None` 的行 = 连上了但上游没报模型名（或没连上），单列一组、如实展示，
    不并入任何已名模型 —— 并入会让"对不上的量"消失在某个模型的数字里。
    """

    provider: str | None = None
    model: str | None = None
    rows: int
    prompt_tokens: int
    completion_tokens: int
    total_tokens: int
    gap_rows: int
    #: 该（供应商,模型）的费用：按配置里的 price_input/price_output（每 1M token）算；没配价为 0。
    cost: float = 0.0


class DailyUsageOut(BaseModel):
    """一天的聚合用量（ccusage 的 daily 视图对应物）。

    `day` 是 **UTC 日历日**字符串（`YYYY-MM-DD`）：与 `created_at` 的 UTC 语义一致，
    聚合口径若混进本地时区，同一行会在"服务器在 UTC、用户在中国"时注意跨日跳变。
    token 列是 SUM 聚合：当天没有任何行有值时是 0（合计语义，见 docstring ②），
    不是 NULL —— "这一天没人用" 与 "这一天有调用但全是洞" 靠 `gap_rows` 分辨。
    """

    day: str
    rows: int
    prompt_tokens: int
    completion_tokens: int
    total_tokens: int
    gap_rows: int
    #: 当天费用：按各模型配置的 price_input/price_output 加权算；没配价的模型不计入。
    cost: float = 0.0


class ChatUsageSummaryOut(BaseModel):
    """当前筛选条件下的合计（**不含分页**：它是对整个结果集的合计）。"""

    rows: int
    prompt_tokens: int
    completion_tokens: int
    total_tokens: int
    #: `usage_note IS NOT NULL` 的行数 = 计量有洞的行数（**不是**"没连上"的行数）。
    gap_rows: int
    #: 全窗口总费用：by_model 各组 cost 之和（没配价的模型不计入）。
    cost: float = 0.0
    by_provider: list[ChatUsageByProvider]
    by_model: list[ChatUsageByModel]
    #: 当前筛选下最早/最晚有数据的 UTC 日历日（`YYYY-MM-DD`，与 `/usage/daily` 同口径），
    #: 空窗口为 None。给前端时间窗控件的快捷段定界用。
    first_day: str | None
    last_day: str | None

# ==================== 过滤条件（两个端点共用，唯一一份）====================
def _conditions(
    *,
    provider: str | None,
    model: str | None,
    session_id: int | None,
    gaps: bool | None,
    start: datetime | None,
    end: datetime | None,
) -> list:
    """把过滤参数翻成 SQLAlchemy 条件列表。

    **两个端点共用这一份**：列表与汇总若各写一遍，症状是"列表筛出来的行数
    与汇总的 `rows` 对不上"，而两边都不会报错 —— 对账工具本身对不上账最难查。
    """
    conds = [ChatMessage.role == "assistant"]
    if provider is not None:
        conds.append(ChatMessage.provider == provider)
    if model is not None:
        conds.append(ChatMessage.model == model)
    if session_id is not None:
        conds.append(ChatMessage.session_id == session_id)
    if gaps is not None:
        # `gaps=True` 只看有洞的；`gaps=False` 只看没洞的。不传 = 都要。
        conds.append(
            ChatMessage.usage_note.is_not(None) if gaps
            else ChatMessage.usage_note.is_(None)
        )
    if start is not None:
        conds.append(ChatMessage.created_at >= start)
    if end is not None:
        conds.append(ChatMessage.created_at <= end)
    return conds


def _gap_count_expr():
    """`usage_note IS NOT NULL` 的计数表达式（汇总与分组共用）。"""
    return func.coalesce(
        func.sum(case((ChatMessage.usage_note.is_not(None), 1), else_=0)), 0
    )


async def _price_map(db: AsyncSession) -> dict[str, tuple[float, float]]:
    """模型名 → (输入单价, 输出单价)，单价是「每 1M token」的金额。

    按 model 名聚合：同名模型配了多条时取最后一条有价的（够用，用量统计不区分同名不同配置）。
    没配价的模型不进这张表，调用方据此按 0 计费并标「未配价」。
    """
    rows = (
        await db.execute(
            select(LLMConfig.model, LLMConfig.price_input, LLMConfig.price_output)
        )
    ).all()
    out: dict[str, tuple[float, float]] = {}
    for model_name, pin, pout in rows:
        if not model_name:
            continue
        if pin is None and pout is None:
            continue
        out[model_name] = (float(pin or 0.0), float(pout or 0.0))
    return out


def _calc_cost(model_name: str | None, prompt: int, completion: int, prices: dict[str, tuple[float, float]]) -> float:
    """按单价表算费用：prompt/1e6*输入价 + completion/1e6*输出价。没配价回 0。"""
    if not model_name or model_name not in prices:
        return 0.0
    pin, pout = prices[model_name]
    return round((prompt or 0) / 1_000_000 * pin + (completion or 0) / 1_000_000 * pout, 6)


# ==================== 端点 ====================
@router.get(
    "/usage",
    response_model=PageOut[ChatUsageOut],
    dependencies=[Depends(require_permission("ai:usage", aliases=("ai:manage",)))],
)
async def list_ai_usage(
    params: PageParams = Depends(page_params),
    provider: Annotated[str | None, Query(description="供应商，精确匹配（openai / claude / …）")] = None,
    model: Annotated[str | None, Query(description="模型名，精确匹配")] = None,
    session_id: Annotated[int | None, Query(description="只看某个会话（从会话页跳过来时用）")] = None,
    gaps: bool | None = Query(
        None, description="true=只看计量有洞的行（usage_note 非空）；false=只看无洞的"
    ),
    start: Annotated[datetime | None, Query(description="起始时间（含）。不带时区偏移时按 UTC 解释")] = None,
    end: Annotated[datetime | None, Query(description="结束时间（含）。同上")] = None,
    db: AsyncSession = Depends(get_db),
):
    """按时间倒序分页返回计量行。

    排序是 `created_at DESC, id DESC` —— **`id` 这个 tiebreaker 不能省**：
    同一秒内的多行若没有全序，`LIMIT/OFFSET` 翻页会重复或漏掉行。

    过滤值里的空串一律按"没传"处理（`app.core.query`）。
    """
    conds = _conditions(
        provider=blank_to_none(provider),
        model=blank_to_none(model),
        session_id=session_id,
        gaps=gaps,
        start=start,
        end=end,
    )
    stmt = (
        select(ChatMessage)
        .where(*conds)
        .order_by(ChatMessage.created_at.desc(), ChatMessage.id.desc())
    )
    rows, total = await paginate(db, stmt, params)
    return page_payload(
        [ChatUsageOut.model_validate(r) for r in rows], total, params
    )


@router.get(
    "/usage/summary",
    response_model=ChatUsageSummaryOut,
    dependencies=[Depends(require_permission("ai:usage", aliases=("ai:manage",)))],
)
async def summarize_ai_usage(
    provider: Annotated[str | None, Query(description="同 `/usage`")] = None,
    model: Annotated[str | None, Query(description="同 `/usage`")] = None,
    session_id: Annotated[int | None, Query(description="同 `/usage`")] = None,
    gaps: Annotated[bool | None, Query(description="同 `/usage`")] = None,
    start: Annotated[datetime | None, Query(description="同 `/usage`")] = None,
    end: Annotated[datetime | None, Query(description="同 `/usage`")] = None,
    db: AsyncSession = Depends(get_db),
):
    """当前筛选条件下的合计 + 按供应商分组。

    **单独一个端点而不是塞进列表响应**：列表响应的形状是分页信封
    （`{items,total,page,page_size,pages}`，`schemas/common.py::PageOut`），
    混进合计会让"分页信封只有一个形状"这条约定破掉 —— 而前端
    `isPageEnvelope` 正是靠这个形状把"后端换了返回结构"变成响亮报错。

    **合计是对整个结果集的**，不是对当前页的：对账时"本页 20 条加起来多少"
    没有意义（翻一页数就变），要看的是"这段时间一共多少"。
    """
    conds = _conditions(
        provider=blank_to_none(provider),
        model=blank_to_none(model),
        session_id=session_id,
        gaps=gaps,
        start=start,
        end=end,
    )

    row = (
        await db.execute(
            select(
                func.count(ChatMessage.id),
                func.coalesce(func.sum(ChatMessage.prompt_tokens), 0),
                func.coalesce(func.sum(ChatMessage.completion_tokens), 0),
                func.coalesce(func.sum(ChatMessage.total_tokens), 0),
                _gap_count_expr(),
                # min/max 的 UTC 日历日（与 `/usage/daily` 同一个 func.date 口径）。
                # 不 coalesce：空窗口本来就是 None，由 out 模型原样透出。
                func.min(func.date(ChatMessage.created_at)),
                func.max(func.date(ChatMessage.created_at)),
            ).where(*conds)
        )
    ).one()

    grouped = (
        await db.execute(
            select(
                ChatMessage.provider,
                func.count(ChatMessage.id),
                func.coalesce(func.sum(ChatMessage.total_tokens), 0),
                _gap_count_expr(),
            )
            .where(*conds)
            # 分组也要有全序：否则同一个筛选下两次请求的分组顺序可能不同，
            # 界面上看起来像"数据变了"。
            .group_by(ChatMessage.provider)
            .order_by(func.count(ChatMessage.id).desc(), ChatMessage.provider)
        )
    ).all()

    grouped_model = (
        await db.execute(
            select(
                ChatMessage.provider,
                ChatMessage.model,
                func.count(ChatMessage.id),
                func.coalesce(func.sum(ChatMessage.prompt_tokens), 0),
                func.coalesce(func.sum(ChatMessage.completion_tokens), 0),
                func.coalesce(func.sum(ChatMessage.total_tokens), 0),
                _gap_count_expr(),
            )
            .where(*conds)
            .group_by(ChatMessage.provider, ChatMessage.model)
            .order_by(
                func.count(ChatMessage.id).desc(),
                ChatMessage.provider,
                ChatMessage.model,
            )
        )
    ).all()

    prices = await _price_map(db)
    by_model = [
        ChatUsageByModel(
            provider=g[0], model=g[1], rows=g[2],
            prompt_tokens=g[3], completion_tokens=g[4],
            total_tokens=g[5], gap_rows=g[6],
            cost=_calc_cost(g[1], g[3], g[4], prices),
        )
        for g in grouped_model
    ]
    total_cost = round(sum(m.cost for m in by_model), 6)

    return ChatUsageSummaryOut(
        rows=row[0],
        prompt_tokens=row[1],
        completion_tokens=row[2],
        total_tokens=row[3],
        gap_rows=row[4],
        cost=total_cost,
        # func.date 在 SQLite 下返回 str、MySQL 下返回 date，str() 归一，否则 pydantic 的 str 字段在 MySQL 下会 500
        first_day=str(row[5]) if row[5] is not None else None,
        last_day=str(row[6]) if row[6] is not None else None,
        by_provider=[
            ChatUsageByProvider(
                provider=g[0], rows=g[1], total_tokens=g[2], gap_rows=g[3]
            )
            for g in grouped
        ],
        by_model=by_model,
    )


@router.get(
    "/usage/daily",
    response_model=list[DailyUsageOut],
    dependencies=[Depends(require_permission("ai:usage", aliases=("ai:manage",)))],
)
async def usage_daily(
    provider: Annotated[str | None, Query(description="同 `/usage`")] = None,
    model: Annotated[str | None, Query(description="同 `/usage`")] = None,
    session_id: Annotated[int | None, Query(description="同 `/usage`")] = None,
    gaps: Annotated[bool | None, Query(description="同 `/usage`")] = None,
    start: Annotated[datetime | None, Query(description="同 `/usage`")] = None,
    end: Annotated[datetime | None, Query(description="同 `/usage`")] = None,
    db: AsyncSession = Depends(get_db),
):
    """按天聚合（ccusage 的 daily 视图）。

    `func.date()` 在 SQLite 与 MySQL 上都能用（`date()` / `DATE()`），
    落库时间本行就是 UTC（`UTCDateTime`），所以 `day` 天然是 UTC 日历日。
    """
    conds = _conditions(
        provider=blank_to_none(provider),
        model=blank_to_none(model),
        session_id=session_id,
        gaps=gaps,
        start=start,
        end=end,
    )
    day_expr = func.date(ChatMessage.created_at).label("day")
    # 按 (天, 模型) 分组：算费用要按各自模型的单价加权，再汇总到天。
    rows = (
        await db.execute(
            select(
                day_expr,
                ChatMessage.model,
                func.count(ChatMessage.id),
                func.coalesce(func.sum(ChatMessage.prompt_tokens), 0),
                func.coalesce(func.sum(ChatMessage.completion_tokens), 0),
                func.coalesce(func.sum(ChatMessage.total_tokens), 0),
                _gap_count_expr(),
            )
            .where(*conds)
            .group_by(day_expr, ChatMessage.model)
            .order_by(day_expr)
        )
    ).all()

    prices = await _price_map(db)
    # 把 (天,模型) 行汇总回「天」：token 相加，cost 按各模型单价加权累加。
    by_day: dict[str, dict] = {}
    for r in rows:
        day = str(r[0])
        model_name, cnt, pt, ct, tt, gap = r[1], r[2], r[3], r[4], r[5], r[6]
        acc = by_day.setdefault(
            day,
            {"rows": 0, "prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0, "gap_rows": 0, "cost": 0.0},
        )
        acc["rows"] += cnt
        acc["prompt_tokens"] += pt
        acc["completion_tokens"] += ct
        acc["total_tokens"] += tt
        acc["gap_rows"] += gap
        acc["cost"] += _calc_cost(model_name, pt, ct, prices)
    return [
        DailyUsageOut(
            day=day,
            rows=a["rows"],
            prompt_tokens=a["prompt_tokens"],
            completion_tokens=a["completion_tokens"],
            total_tokens=a["total_tokens"],
            gap_rows=a["gap_rows"],
            cost=round(a["cost"], 6),
        )
        for day, a in sorted(by_day.items())
    ]


#: CSV 表头。**与 `ChatUsageOut` 的字段一一对应**，顺序也照它。
USAGE_CSV_HEADER = [
    "id", "时间", "会话id", "供应商", "模型",
    "输入token", "输出token", "合计token", "计量缺口", "耗时ms",
]

#: JSON 导出的键（与 _usage_csv_row 的列同序等长；中文表头不能当机读键）
USAGE_JSON_KEYS = [
    "id", "created_at", "session_id", "provider", "model",
    "prompt_tokens", "completion_tokens", "total_tokens", "usage_note",
    "duration_ms",
]

def _usage_csv_row(r: ChatMessage) -> list:
    return [
        r.id, r.created_at, r.session_id, r.provider, r.model,
        r.prompt_tokens, r.completion_tokens, r.total_tokens, r.usage_note,
        r.duration_ms,
    ]


@router.get(
    "/usage/export",
    dependencies=[Depends(require_permission("ai:usage", aliases=("ai:manage",)))],
)
async def export_ai_usage(
    request: Request,
    provider: Annotated[str | None, Query(description="同 `/usage`")] = None,
    model: Annotated[str | None, Query(description="同 `/usage`")] = None,
    session_id: Annotated[int | None, Query(description="同 `/usage`")] = None,
    gaps: Annotated[bool | None, Query(description="同 `/usage`")] = None,
    start: Annotated[datetime | None, Query(description="同 `/usage`")] = None,
    end: Annotated[datetime | None, Query(description="同 `/usage`")] = None,
    format: Annotated[str, Query(description="导出格式：csv（默认）/ json")] = "csv",
    db: AsyncSession = Depends(get_db),
):
    """把**当前筛选下的全部**计量行导出成 CSV 或 JSON（`?format=`，§1.12h）。

    与列表端点的差别只有三点，与审计的导出端点**完全同构**：
    **不分页**（对账要全部行）、**有上限且超限响亮报错**（绝不静默截断）、
    **权限点与列表相同**（`ai:usage`）。

    **token 为 NULL 时 CSV 里是空单元格**，不是 `0`：`NULL` 有两种成因
    （没连上 / 连上了但上游没给），写成 0 会让"洞"与"没用过"变成同一个数 ——
    而导出唯一的用途就是对账（见 `core/csv_export.py` 的 docstring ①）。
    缺口原因写在「计量缺口」那一列。
    """
    fmt = blank_to_none(format) or "csv"
    check_vocabulary("format", fmt, EXPORT_FORMATS)
    conds = _conditions(
        provider=blank_to_none(provider),
        model=blank_to_none(model),
        session_id=session_id,
        gaps=gaps,
        start=start,
        end=end,
    )
    stmt = select(ChatMessage).where(*conds)
    total = await db.scalar(select(func.count()).select_from(stmt.subquery())) or 0
    # 敏感的读：显式标注强制留痕（GET 默认不记）。标在 ensure_exportable 之前，
    # 超限被 400 拒掉的尝试同样留痕
    mark_audit(
        request,
        action="ai_usage.export",
        target_type="chat_usage",
        summary=f"导出 AI 计量 {total} 条",
        detail={
            "rows": total,
            "format": fmt,
            "filters": {
                "provider": provider, "model": model, "session_id": session_id,
                "gaps": gaps, "start": start, "end": end,
            },
        },
    )
    ensure_exportable(total, what="计量记录")

    rows = (
        await db.execute(
            stmt.order_by(ChatMessage.created_at.desc(), ChatMessage.id.desc())
        )
    ).scalars().all()
    if fmt == "json":
        return json_response(
            stamped_filename("ai-usage", ext="json"),
            USAGE_JSON_KEYS,
            (_usage_csv_row(r) for r in rows),
        )
    return csv_response(
        stamped_filename("ai-usage"), USAGE_CSV_HEADER, (_usage_csv_row(r) for r in rows)
    )
