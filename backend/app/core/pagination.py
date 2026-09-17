"""统一列表分页（§1.12b 引入 · §1.12d 铺开）。

在此之前全仓**没有任何分页**：列表端点一律全量返回，只有若干处零散的 `.limit(N)`
用于"最近 N 条"。审计表是第一个**不能**全量返回的列表 —— 它只增不减，
上线一年后一次 `GET /audit-logs` 会把几十万行读进内存再序列化。

本模块是「列表返回多少、怎么翻页」的**唯一权威来源**，分两类口径：

**① 真分页**（列表页，用户要能翻到第 N 页）

  - 请求：`page`（1 起）/ `page_size`（1 .. `MAX_PAGE_SIZE`）
  - 响应：`{items, total, page, page_size, pages}`（`app.schemas.common.PageOut`）

**② 「最近 N 条」**（仪表盘卡片、铃铛下拉 —— 本来就没有第 2 页）

  - 请求：`limit`（1 .. `MAX_RECENT`），唯一入口是 :data:`RecentLimit` 注解
    （上限不是 `MAX_RECENT` 时用 :func:`recent_limit` 工厂）
  - 响应：还是各端点自己的形状，不套 `PageOut`（没有 `total` 可言）

## §1.12d 实测到的那个坑（写在这里，因为它就是本模块存在的理由）

铺开之前 `execution/records` 与 `reports` 长这样：``limit: int = 50`` ——
**无上限**、**无 `total`**、参数名还是 `limit`。于是
``GET /execution/records?page_size=200`` 里的 `page_size` 被 FastAPI
**静默忽略**（未知查询参数不报错），调用方拿到 50 条却以为拿到了 200 条。
`backend/scripts/_clean_gate_records.py` 就是这样：它按 200 条找门禁造数，
只看到 50 条，打印"复查：还剩 0 条"并**以退出码 0 结束** ——
第 51 条之后的造数一条没删，脚本报成功。这与 §7.1「坏契约静默降级」同一个病：
**参数名不认识时不能沉默**，而唯一的解法是让"分页"这件事只有一个名字。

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
#: 每页上限。**必须存在**：没有它，`?page_size=1000000` 就是一次内存放大攻击，
#: 而审计表恰恰是最容易被这样拉的那张表。
MAX_PAGE_SIZE = 200
#: 「最近 N 条」类端点的上限。**与 `MAX_PAGE_SIZE` 是两个数**：那个是"一页最多多少行"，
#: 这个是"卡片/下拉最多显示几条" —— 语义不同，合成一个数会让其中一方被迫迁就另一方
#: （仪表盘要 8 条却被迫允许 200 条，或审计要 200 行却被迫只给 8 行）。
#:
#: 取 **100** 而不是跟 `MAX_PAGE_SIZE` 一样取 200，是**故意的**：本仓最大的一处
#: "最近 N 条"需求是铃铛下拉的 100（`notifications.py` 的 `le=100`），
#: 真分页才需要 200。两个数相等时"它们是两件事"这句话就**无法被测试验证**了 ——
#: 谁把两者合并成一个常量，测试照样绿。`MAX_RECENT < MAX_PAGE_SIZE` 这条不等式
#: 由 `tests/test_pagination.py` 钉住。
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
    """FastAPI 依赖：把查询串里的 `page` / `page_size` 解析成 `PageParams`。

    用法：``params: PageParams = Depends(page_params)``。
    """
    return PageParams(page=page, page_size=page_size)


def recent_limit(maximum: int) -> Any:
    """注解工厂：上限**不是** :data:`MAX_RECENT` 时用它。

    用法：``limit: recent_limit(20) = 5``（默认值仍然是普通的 `int`，见下）。

    只有确实需要另一个量级时才用；绝大多数端点写 :data:`RecentLimit` 即可。
    显式写出来的那处就是可被 grep 到的例外。
    """
    return Annotated[int, Query(ge=1, le=maximum)]


#: 「最近 N 条」类端点的 `limit` 注解 —— **唯一入口**。
#:
#: 用法：``limit: RecentLimit = 8``。
#:
#: ## 为什么要有它
#:
#: 这类端点（仪表盘卡片、铃铛下拉）与真分页不同：它们**本来就只要最近几条**，
#: 没有"翻到第 2 页"的语义，所以不该硬套 `page/page_size`。但原先四处各自写
#: ``limit: int = 8`` —— 四个地方四个默认值，而且**三处都没有上限**：
#: ``?limit=999999999`` 就是一次全表读，所谓"只取 8 条"只对不传参的调用方成立。
#: 当时只有 `notifications.py` 自己补了 ``le=100``，成了唯一正确的那一个；
#: 正因为只有它一个正确，说明"上限"这件事当时**没有任何地方可挂**。
#: 现在挂在这里，并由 `tests/test_pagination.py` 的 AST 守卫钉住。
#:
#: ## 为什么是 `Annotated` 而不是「`Query(...)` 当默认值」
#:
#: ``limit: int = Query(8, ge=1, le=200)`` 也合法（`notifications.py` 就是这写法），
#: 但它把**默认值本身**变成了一个 `Query` 对象。经 FastAPI 的依赖注入进来时
#: 没问题（会被解析成 `8`），可一旦有人**直接调这个端点函数**——本仓的测试
#: 就这么干（`tests/test_perf_ops.py` 的 `perf_summary(db=db)`）——`limit` 拿到的
#: 是 `Query` 实例，`select(...).limit(Query)` 要到**运行时**才炸，
#: 而且炸在一个跟分页八竿子打不着的地方。
#:
#: `Annotated` 把约束挂在**类型**上、默认值保持真正的 `int`，于是两条路都对。
#: 这不是风格偏好：`Annotated` 是 FastAPI 0.95+ 推荐的写法，本仓的 FastAPI 是 0.110。
RecentLimit = Annotated[int, Query(ge=1, le=MAX_RECENT)]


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
