"""统一列表分页（§1.12b 引入 · §1.12d 铺开）。

在此之前全仓**没有任何分页**：列表端点一律全量返回，只有 16 处零散的 `.limit(N)`
用于"最近 N 条"。审计表是第一个**不能**全量返回的列表 —— 它只增不减，
上线一年后一次 `GET /audit-logs` 会把几十万行读进内存再序列化。

所以这里立一个唯一口径，供 §1.12d 把其余列表端点统一过来：

  - 请求：`page`（1 起）/ `page_size`（1 .. `MAX_PAGE_SIZE`）
  - 响应：`{items, total, page, page_size, pages}`（`app.schemas.common.PageOut`）

三件必须一起给、不能只给一半的东西：

  - **`total`**：只给 `items` 的话，前端判断"有没有下一页"只能看本页是否满 ——
    恰好满页时会多出一个空页。`total` 让"共 N 条 / 第 x/y 页"是真的。
  - **`page_size` 回显**：请求值可能被上限截断（要 5000 → 实际 200），
    不回显的话前端算出来的页码和实际页数对不上。
  - **`pages`**：由 `total` 与 `page_size` 派生，**唯一来源是本模块的 `page_payload`**。
    让前端自己算就有两种取整口径（`ceil` 与 `//` 各写一遍），两边必然分岔。

两条读取期容错（与"写入期校验"相反，见仓库约定）：

  - `page_size` 超上限**截断**而不是 422：读接口对客户端宽容一点，
    要 5000 就给 200 行，`total` 与 `page_size` 会把实情说清楚。
  - `page` 超出总页数**不报错**，返回空 `items`（`total` 照给）：翻到最后一页后
    又删了几条，用户再点"下一页"就会越界 —— 报 404 比空列表更让人困惑。
"""
from __future__ import annotations

from dataclasses import dataclass
from math import ceil
from typing import Any

from fastapi import Query
from sqlalchemy import func, select

__all__ = [
    "DEFAULT_PAGE_SIZE",
    "MAX_PAGE_SIZE",
    "PageParams",
    "page_params",
    "page_payload",
    "paginate",
]

#: 默认每页条数。20 是"一屏看得完、又不必翻太多次"的折中。
DEFAULT_PAGE_SIZE = 20
#: 每页上限。**必须存在**：没有它，`?page_size=1000000` 就是一次内存放大攻击，
#: 而审计表恰恰是最容易被这样拉的那张表。
MAX_PAGE_SIZE = 200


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
    """FastAPI 依赖：把查询串里的 `page` / `page_size` 解析成 `PageParams`。

    用法：``params: PageParams = Depends(page_params)``。
    """
    return PageParams(page=page, page_size=page_size)


async def paginate(
    db: Any, stmt: Any, params: PageParams
) -> tuple[list[Any], int]:
    """跑两条查询：总数 + 当前页。返回 `(rows, total)`。

    **只接受普通列查询**（`select(Model).where(...)`）。带 `joinedload` 的语句
    交给 `stmt.subquery()` 会触发 SAWarning 甚至生成错的 FROM，那种场景要自己
    传一个 `count` 语句 —— 本仓目前的列表端点都没有这种形态，先不提前抽象。

    计数走子查询而不是 `len(rows)`：后者只数到"当前页有几条"，
    而分页要的是**全量**条数。
    """
    count_stmt = select(func.count()).select_from(stmt.order_by(None).subquery())
    total = int(await db.scalar(count_stmt) or 0)
    page_stmt = stmt.limit(params.page_size).offset(params.offset)
    rows = (await db.execute(page_stmt)).scalars().all()
    return list(rows), total


def page_payload(items: list[Any], total: int, params: PageParams) -> dict[str, Any]:
    """组装分页响应体（`pages` 的唯一计算点）。

    `pages` 用 `ceil(total / page_size)`；`total == 0` 时是 **0 页**而不是 1 页
    （"共 0 条、第 0 页"比"共 0 条、第 1 页"少一点自相矛盾）。
    """
    return {
        "items": items,
        "total": total,
        "page": params.page,
        "page_size": params.page_size,
        "pages": ceil(total / params.page_size) if total else 0,
    }
