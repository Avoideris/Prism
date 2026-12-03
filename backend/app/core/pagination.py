"""统一列表分页（§1.12b 引入 · §1.12d 铺开）。

「列表返回多少、怎么翻页」的唯一权威来源，两类口径：
① 真分页（列表页）：请求 page（1 起）/ page_size（1..MAX_PAGE_SIZE）；
   响应 {items, total, page, page_size, pages}（schemas.common.PageOut）。
② 「最近 N 条」（仪表盘卡片、铃铛下拉）：请求 limit（1..MAX_RECENT），入口是 RecentLimit 注解；
   响应各端点自己的形状，不套 PageOut。

存在理由：无上限/无 total 的 `limit: int = 50` 会让未知参数（如 page_size）被 FastAPI 静默忽略，
调用方拿到 50 条却以为拿到 200 条（同 §7.1「坏契约静默降级」）。故分页只能有一个名字。
三件必须一起给：total（否则满页会多出空页）、page_size 回显（可能被上限截断）、pages（本模块唯一计算点）。

两条读取期容错：page_size 超上限截断而非 422；page 超出总页数返回空 items（不报 404）。
"""
from __future__ import annotations

from dataclasses import dataclass
from math import ceil
from typing import Annotated, Any

from fastapi import Query
from sqlalchemy import func, select

__all__ = [
    "DEFAULT_PAGE_SIZE",
    "MAX_PAGE_SIZE",
    "MAX_RECENT",
    "PageParams",
    "RecentLimit",
    "page_params",
    "page_payload",
    "paginate",
    "recent_limit",
]

#: 默认每页条数。20 是"一屏看得完、又不必翻太多次"的折中。
DEFAULT_PAGE_SIZE = 20
#: 每页上限。必须存在，否则 ?page_size=1000000 是内存放大攻击。
MAX_PAGE_SIZE = 200
#: 「最近 N 条」上限。与 MAX_PAGE_SIZE 是两个数（一页多少行 vs 卡片/下拉显示几条）。
#: 取 100 而非 200 是故意的：MAX_RECENT < MAX_PAGE_SIZE 这条不等式由 tests/test_pagination.py 钉住。
MAX_RECENT = 100


@dataclass
class PageParams:
    """归一化后的分页参数（`page` / `page_size` 都已夹到合法区间）。"""

    page: int = 1
    page_size: int = DEFAULT_PAGE_SIZE

    def __post_init__(self) -> None:
        self.page = max(1, int(self.page))
        self.page_size = min(MAX_PAGE_SIZE, max(1, int(self.page_size)))

    @property
    def offset(self) -> int:
        return (self.page - 1) * self.page_size


async def page_params(
    page: int = Query(1, ge=1, description="页码，从 1 开始"),
    page_size: int = Query(
        DEFAULT_PAGE_SIZE, ge=1, description=f"每页条数，上限 {MAX_PAGE_SIZE}（超出会截断）"
    ),
) -> PageParams:
    """FastAPI 依赖：把 page / page_size 解析成 PageParams。用法：Depends(page_params)。"""
    return PageParams(page=page, page_size=page_size)


def recent_limit(maximum: int) -> Any:
    """注解工厂：上限不是 MAX_RECENT 时用它。用法：limit: recent_limit(20) = 5。

    绝大多数端点写 RecentLimit 即可；用它的那处是可被 grep 到的例外。
    """
    return Annotated[int, Query(ge=1, le=maximum)]


#: 「最近 N 条」端点的 limit 注解 —— 唯一入口。用法：limit: RecentLimit = 8。
#: 带上限（否则 ?limit=999999999 是全表读），由 tests/test_pagination.py 的 AST 守卫钉住。
#: 用 Annotated 而非「Query(...) 当默认值」：后者在直接调端点函数时 limit 拿到的是 Query 实例，
#: select(...).limit(Query) 运行时才炸。Annotated 把约束挂类型上、默认值保持 int，两条路都对。
RecentLimit = Annotated[int, Query(ge=1, le=MAX_RECENT)]


async def paginate(
    db: Any, stmt: Any, params: PageParams
) -> tuple[list[Any], int]:
    """跑两条查询：总数 + 当前页，返回 (rows, total)。

    只接受普通列查询（select(Model).where(...)）；带 joinedload 的要自己传 count 语句。
    计数走子查询而非 len(rows)（后者只数当前页）。
    """
    count_stmt = select(func.count()).select_from(stmt.order_by(None).subquery())
    total = int(await db.scalar(count_stmt) or 0)
    page_stmt = stmt.limit(params.page_size).offset(params.offset)
    rows = (await db.execute(page_stmt)).scalars().all()
    return list(rows), total


def page_payload(items: list[Any], total: int, params: PageParams) -> dict[str, Any]:
    """组装分页响应体（pages 的唯一计算点）。pages=ceil(total/page_size)；total==0 时为 0 页。"""
    return {
        "items": items,
        "total": total,
        "page": params.page,
        "page_size": params.page_size,
        "pages": ceil(total / params.page_size) if total else 0,
    }
