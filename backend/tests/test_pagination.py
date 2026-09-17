"""统一列表分页（§1.12d）。

## 这一组钉住什么

`core/pagination.py` 是「列表返回多少、怎么翻页」的**唯一权威来源**，
`schemas/common.py::PageOut` 是唯一的响应形状。§1.12b 立了基元但只有审计在用；
§1.12d 把它铺开，并顺手堵掉铺开前**实测到的那个静默截断**：

    铺开前 `GET /execution/records` 的签名是 `limit: int = 50` —— 无上限、
    无 `total`、参数名是 `limit`。于是 `?page_size=200` 里的 `page_size` 是
    **未知查询参数**，FastAPI 不报错、直接忽略，调用方拿到 50 条却以为 200 条。
    `backend/scripts/_clean_gate_records.py` 就这么被骗了：它按 200 条找门禁造数、
    只看到 50 条，打印"复查：还剩 0 条"并**以退出码 0 结束**。

所以这里不只有"分页能翻"这种正向断言，还有三条**反静默**的：

1. `page_size` 必须真的改变返回条数（原缺陷的直接回归锁）；
2. 任何 `limit` 参数必须**带上限**（AST 守卫，见第 4 节）；
3. 守卫本身要能红（判据变异，见 `test_the_guard_catches_a_bare_literal`）——
   产品变异证明产品对，判据变异才证明判据对。

## 为什么分四节

纯基元语义（不碰 DB）／`recent_limit` 的参数面／AST 守卫／端到端。
前两节跑得极快且失败信息精确；端到端只负责证明"接线接上了"。
把语义全塞进端到端会让一次回归要起十次 app 才定位得到一行。
"""
from __future__ import annotations

import ast
from math import ceil
from pathlib import Path

import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.v1 import execution as execution_api
from app.api.v1 import reports as reports_api
from app.api.v1.auth import get_current_user_dep
from app.core.exceptions import register_exception_handlers
from app.core.pagination import (
    DEFAULT_PAGE_SIZE,
    MAX_PAGE_SIZE,
    MAX_RECENT,
    PageParams,
    RecentLimit,
    page_payload,
    recent_limit,
)
from app.database import get_db
from app.models.execution import ExecutionRecord
# 别名导入：直接 `from ... import TestReport` 会让 pytest 把**模型类**当测试类收集
# （名字以 `Test` 开头），每次跑都吐一条 PytestCollectionWarning。
from app.models.execution import TestReport as ReportRow

#: `app/api/v1/` —— AST 守卫的扫描根。**从测试文件反推仓库根**，
#: 不写绝对路径：这个仓在 CI 与开发机上位置不同。
API_PKG = Path(__file__).resolve().parents[1] / "app" / "api" / "v1"


# ==================== 0. 夹具 ====================


class _Role:
    def __init__(self, permissions: str | None):
        self.permissions = permissions


class _User:
    """够 `require_permission` 用的最小用户：这里一律超管，权限不在本组被测范围内。"""

    def __init__(self, perms: str | None = "exec:view"):
        self.id = 1
        self.is_superuser = True
        self.roles = [_Role(perms)] if perms is not None else []


@pytest.fixture
async def paged_db(tmp_path):
    """文件库 + 全表（`create_all`）。

    **不需要 monkeypatch `async_session_maker`**（对比 conftest 的 `audit_db`）：
    本组只打经过 `Depends(get_db)` 的读端点，没有任何"自己开会话写库"的路径
    （审计那类才有）。少一次 monkeypatch 就少一个"忘了改所以污染真库"的机会。

    文件库而非 `:memory:`：与 `audit_db` 同一理由，`aiosqlite` 下 `:memory:`
    走 StaticPool，连接之间共享同一个内存库，测试之间会互相看见对方的行。
    """
    from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

    import app.models  # noqa: F401  注册全部模型，否则建表时 FK 找不到目标表
    from app.database import Base

    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'paged.db'}")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    maker = async_sessionmaker(engine, expire_on_commit=False)
    async with maker() as session:
        yield session
    await engine.dispose()


def _app(db: AsyncSession, *routers) -> FastAPI:
    app = FastAPI()
    register_exception_handlers(app)
    for r in routers:
        app.include_router(r.router, prefix="/api/v1")

    async def _override_db():
        yield db

    async def _override_user() -> _User:
        return _User()

    app.dependency_overrides[get_db] = _override_db
    app.dependency_overrides[get_current_user_dep] = _override_user
    return app


async def _get(app: FastAPI, url: str, **params):
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        return await client.get(url, params=params)


async def _seed_records(db: AsyncSession, count: int) -> list[int]:
    """插 `count` 条执行记录，返回 id（升序）。

    `project_id` 直接给 1 而不先建项目：本仓 SQLite 的外键约束是关的
    （见 `reports.list_reports` 那段注释——`ondelete=CASCADE` 从未触发过）。
    本组只读列表，不涉及级联，省一步造数。
    """
    ids: list[int] = []
    for i in range(count):
        row = ExecutionRecord(
            project_id=1,
            name=f"用例-{i:03d}",
            target_type="case",
            target_id=i + 1,
            status="passed",
            total=3,
            passed=3,
        )
        db.add(row)
        await db.flush()
        ids.append(row.id)
    await db.commit()
    return ids


# ==================== 1. 基元语义 ====================


def test_page_size_is_clamped_to_the_maximum():
    """没有上限时 `?page_size=1000000` 就是一次内存放大攻击。"""
    assert PageParams(page=1, page_size=10_000_000).page_size == MAX_PAGE_SIZE


def test_page_size_has_a_floor_of_one():
    """`page_size=0` 在 SQL 里是 `LIMIT 0` —— 静默返回空列表，比报错更难查。"""
    assert PageParams(page=1, page_size=0).page_size == 1
    assert PageParams(page=1, page_size=-5).page_size == 1


def test_page_has_a_floor_of_one():
    """第 0 页与第 -1 页在 `OFFSET` 下会算成负数，SQLite 当 0 处理、
    别的方言直接报错 —— 读接口对客户端宽容，夹到 1 而不是 422。"""
    assert PageParams(page=0, page_size=10).page == 1
    assert PageParams(page=-3, page_size=10).page == 1


def test_offset_is_derived_from_the_clamped_values():
    """`offset` 必须用**夹取后**的 page_size 算：拿原始值算会与 `LIMIT` 错位，
    表现为翻页时漏行（第 2 页从第 501 行开始，而第 1 页只给了 200 行）。"""
    p = PageParams(page=3, page_size=10_000_000)
    assert p.offset == (3 - 1) * MAX_PAGE_SIZE


def test_pages_is_the_ceiling_of_total_over_page_size():
    assert page_payload([], 25, PageParams(page=1, page_size=10))["pages"] == 3
    assert page_payload([], 30, PageParams(page=1, page_size=10))["pages"] == 3


def test_empty_result_reports_zero_pages():
    """「共 0 条、第 0 页」而不是「共 0 条、第 1 页」—— 后者自相矛盾。"""
    body = page_payload([], 0, PageParams())
    assert body["pages"] == 0
    assert body["items"] == []
    assert body["total"] == 0


def test_payload_echoes_the_effective_page_size_not_the_requested_one():
    """请求 5000 → 实际 200，回显的必须是 **200**。

    回显请求值的话前端会算成 ceil(total/5000) 页，而每页只有 200 行 ——
    页码与实际内容对不上，且这个错只在"要得比上限多"时才出现。
    """
    body = page_payload([], 1000, PageParams(page=1, page_size=5000))
    assert body["page_size"] == MAX_PAGE_SIZE
    assert body["pages"] == ceil(1000 / MAX_PAGE_SIZE)


def test_payload_shape_is_the_agreed_five_keys():
    """字段名必须与 `schemas/common.PageOut` 逐字一致。

    这里钉死一份字面量是**故意的**：`PageOut` 是从 `page_payload` 的返回值校验过去的，
    两边同时改名会一起改、测试照样绿。用字面量钉住才能让"改字段名"变成一次显式的决定。
    """
    assert set(page_payload([], 0, PageParams())) == {
        "items",
        "total",
        "page",
        "page_size",
        "pages",
    }
    assert DEFAULT_PAGE_SIZE == 20


# ==================== 2. `recent_limit`（"最近 N 条"的唯一入口）====================


def _bounds(q) -> tuple[object, object]:
    """从 FastAPI `Query` 对象里取出 `(ge, le)`。

    FastAPI 0.110 不把约束挂在实例属性上（`q.le` 会 `AttributeError`）——
    它们进了 Pydantic 的 `FieldInfo.metadata`，形如 `[Ge(ge=1), Le(le=20)]`。
    这是 Pydantic v2 存约束的**公开**位置，不是 `_` 私有名，可以依赖。

    为什么不改成"起个 app 看 OpenAPI"：那已经在第 4 节用真端点验过了
    （`?limit=999999999` 必须 422）—— 那里验的是**约束真的生效**，
    这里验的是**约束被正确构造**，两件事分开测，失败信息才指得准。
    """
    ge = le = None
    for m in getattr(q, "metadata", []):
        if hasattr(m, "ge"):
            ge = m.ge
        if hasattr(m, "le"):
            le = m.le
    return ge, le


def _annotation_bounds(annotation: object) -> tuple[object, object]:
    """从一个 `Annotated[int, Query(...)]` 注解里取出 `(ge, le)`。"""
    return _bounds(annotation.__metadata__[-1])


def test_recent_limit_annotation_carries_the_default_cap():
    """`RecentLimit` 是"最近 N 条"的默认上限。"""
    assert _annotation_bounds(RecentLimit) == (1, MAX_RECENT)


def test_recent_limit_factory_accepts_an_explicit_maximum():
    """需要另一个量级时显式写出来 —— 显式的那处就是可被 grep 到的例外。"""
    assert _annotation_bounds(recent_limit(20)) == (1, 20)


def test_recent_limit_annotation_keeps_a_plain_int_default():
    """**这条锁住一个只会在运行时炸的陷阱。**

    ``limit: int = Query(8, ge=1, le=200)`` 也合法，但默认值是个 `Query` 对象：
    经 FastAPI 注入进来会被解析成 8，可**直接调这个端点函数**时拿到的是 `Query` 实例，
    `select(...).limit(Query)` 要到运行时才炸 —— 而本仓的测试就这么调
    （`tests/test_perf_ops.py` 的 `perf_summary(db=db)`）。

    `Annotated` 形式让默认值保持真正的 `int`。所以这里断言的是**默认值类型**，
    不是"能不能通过 FastAPI 调用" —— 后者两种写法都过，测不出这个区别。
    """
    import inspect

    from app.api.v1 import dashboard as dashboard_api

    for fn in (dashboard_api.recent_executions, dashboard_api.perf_summary):
        sig = inspect.signature(fn)
        default = sig.parameters["limit"].default
        assert isinstance(default, int) and not isinstance(default, bool), (
            f"{fn.__name__} 的 limit 默认值是 {type(default).__name__} 而不是 int；"
            "直接调用这个端点函数会在运行时炸"
        )


def test_the_recent_cap_is_strictly_below_the_page_cap():
    """两个数是**故意**分开的：合成一个会让其中一方被迫迁就另一方
    （仪表盘要 8 条却被迫允许 200 条，或审计要 200 行却被迫只给 8 行）。

    断言的是**严格小于**而不是 `is not`：两个常量恰好相等时
    "它们是两件事"这句话就无法被验证了（谁把它们合并成一个，测试照样绿），
    而 `is not` 还会被小整数缓存骗过 —— `200 is not 200` 是 `False`，
    于是这条断言在"相等"这种最该红的情况下**恰好不红**。
    """
    assert MAX_RECENT < MAX_PAGE_SIZE


# ==================== 3. AST 守卫：路由上的 `limit` 必须带上限 ====================

#: FastAPI 的路由动词。用来识别"这是路由处理函数"，而不是普通辅助函数。
_HTTP_VERBS = {"get", "post", "put", "patch", "delete", "head", "options"}
#: 直接当注解用的、自带上限的类型别名。
_BOUNDED_ANNOTATIONS = {"RecentLimit"}
#: 返回"带上限的注解"的工厂。
_BOUNDED_ANNOTATION_FACTORIES = {"recent_limit"}


def _is_route_handler(node: ast.AST) -> bool:
    """函数上有没有 `@router.<动词>(...)` 这类装饰器。"""
    if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
        return False
    for dec in node.decorator_list:
        target = dec.func if isinstance(dec, ast.Call) else dec
        if isinstance(target, ast.Attribute) and target.attr in _HTTP_VERBS:
            return True
    return False


def _bounded_annotation(annotation: ast.expr | None) -> str | None:
    """注解自带上限时返回它的源码，否则 `None`。

    认三种写法：

    - ``RecentLimit``（`core/pagination` 里的类型别名，上限 = `MAX_RECENT`）
    - ``recent_limit(20)``（上限不是 `MAX_RECENT` 时的显式写法）
    - 直接铺开的 ``Annotated[int, Query(ge=1, le=100)]``

    判据基于 `ast.unparse` 出来的**语法结构**，不是原文搜字符串 ——
    搜字符串会把注释和 docstring 里的示例一起匹配上。
    """
    if annotation is None:
        return None
    src = ast.unparse(annotation)
    if src in _BOUNDED_ANNOTATIONS:
        return src
    if (
        isinstance(annotation, ast.Call)
        and ast.unparse(annotation.func) in _BOUNDED_ANNOTATION_FACTORIES
    ):
        return src
    if "Annotated" in src and "Query" in src and "le=" in src:
        return src
    return None


def _limit_defaults(source: str, where: str) -> tuple[list[str], list[str]]:
    """扫一份源码，返回 `(违规, 已确认合法)`。

    **只扫路由处理函数**（带 `@router.<动词>` 装饰器的那些）。普通辅助函数的
    形参也叫 `limit`（`ai/chat.py::_clip_middle(text, limit)`），它不是查询参数、
    没有"上限"可言；若靠"有没有默认值"去区分，写一个必填的
    `limit: int` 查询参数就能从守卫底下溜过去。用装饰器区分是**结构性**的。

    对路由上的 `limit`：

    - 注解自带上限（`RecentLimit` / `recent_limit(n)` / `Annotated[..., Query(le=...)]`）→ 合法
    - 默认值是带 `le=` 的 `Query(...)` → 合法（`notifications.py` 的历史写法）
    - 其余一律违规：裸字面量（`= 50`）无上限，不带 `le` 的 `Query(50)`
      看着像收口了、其实一样无上限。
    """
    bad: list[str] = []
    ok: list[str] = []
    for node in ast.walk(ast.parse(source)):
        if not _is_route_handler(node):
            continue
        pairs = list(
            zip(
                node.args.posonlyargs + node.args.args,
                [None] * (len(node.args.posonlyargs + node.args.args) - len(node.args.defaults))
                + list(node.args.defaults),
            )
        ) + list(zip(node.args.kwonlyargs, node.args.kw_defaults))
        for arg, default in pairs:
            if arg.arg != "limit":
                continue
            annotation = _bounded_annotation(arg.annotation)
            if annotation:
                ok.append(f"{where}:{node.lineno} limit: {annotation}")
                continue
            if isinstance(default, ast.Call):
                name = ast.unparse(default.func)
                if name == "Query" and any(k.arg == "le" for k in default.keywords):
                    ok.append(f"{where}:{node.lineno} limit = Query(..., le=...)")
                    continue
                bad.append(
                    f"{where}:{node.lineno} limit = {ast.unparse(default)}（缺上限）"
                )
                continue
            bad.append(
                f"{where}:{node.lineno} limit 默认值 {ast.unparse(default)} 且注解无上限"
                if default is not None
                else f"{where}:{node.lineno} limit 无注解也无默认值（无上限的必填查询参数）"
            )
    return bad, ok


def test_no_unbounded_limit_survives_in_the_api_package():
    """`app/api/v1/` 的路由上不许再出现无上限的 `limit`。

    §1.12d 铺开前有 **4 处**（`dashboard` 2、`execution/records` 1、`reports` 1），
    其中 3 处完全没有上限。它们不是"忘了写"，而是**当时没有任何地方可以挂这个上限**——
    唯一写对的 `notifications.py` 自己手写了 `le=100`。现在挂 `RecentLimit`，
    这条守卫保证它不会退回去。
    """
    files = sorted(API_PKG.rglob("*.py"))
    assert files, f"没扫到任何文件，扫描根不对：{API_PKG}"
    bad: list[str] = []
    ok: list[str] = []
    for f in files:
        b, o = _limit_defaults(f.read_text(encoding="utf-8"), f.name)
        bad += b
        ok += o
    assert not bad, (
        "以下路由的 limit 参数没有上限，请改用 core/pagination.RecentLimit"
        "（或注解形式的 recent_limit(n)）：\n  " + "\n  ".join(bad)
    )
    # 反向锁：`ok` 不能是空集。全扫不到时上面那条也会绿，而绿的原因是"没扫到"。
    assert len(ok) >= 3, f"只认到 {len(ok)} 处合法 limit，守卫可能已失效：{ok}"


def test_the_guard_catches_a_bare_literal():
    """**判据变异**：产品变异证明产品对，判据变异才证明判据对。

    没有这一条，守卫里的 `bad` 分支可以因为任何原因永远为空（写错 `arg.arg`、
    `defaults` 与 `args` 错位……）而测试全绿 —— 一个永远不红的守卫比没有守卫更糟：
    它给出"这件事有人管"的错觉。
    """
    bad, ok = _limit_defaults(
        "from fastapi import Query\n"
        "@router.get('/a')\n"
        "async def a(limit: int = 50): ...\n"
        "@router.get('/b')\n"
        "async def b(limit: int = Query(50)): ...\n"
        "@router.get('/c')\n"
        "async def c(limit: int = Query(50, le=200)): ...\n"
        "@router.get('/d')\n"
        "async def d(limit: RecentLimit = 8): ...\n"
        "@router.get('/e')\n"
        "async def e(limit: recent_limit(20) = 5): ...\n"
        "@router.get('/f')\n"
        "async def f(limit: int): ...\n"
        # 普通辅助函数：名字也叫 limit，但它不是查询参数，守卫不该碰它
        "def _clip(text: str, limit: int) -> str: ...\n",
        "synthetic.py",
    )
    assert len(bad) == 3, bad
    assert "synthetic.py:3" in bad[0] and "无上限" in bad[0]
    assert "synthetic.py:5" in bad[1] and "缺上限" in bad[1]
    # `f` 是**必填**的查询参数：没有默认值、注解也没上限。靠"有没有默认值"区分
    # 辅助函数的守卫会漏掉它 —— 用装饰器识别路由才拦得住。
    assert "synthetic.py:13" in bad[2] and "必填" in bad[2]
    # 合法的是 c / d / e 三处；辅助函数不计入（避免守卫靠它凑够反向锁的下限）
    assert len(ok) == 3, ok


def test_the_guard_would_catch_the_shape_that_was_actually_there():
    """把**铺开前的真实签名**喂给判据，必须红。

    比上面那条更具体：上面是构造的，这条是从缺陷现场抄回来的。
    两个都在，是为了让"守卫失效"这件事在两种失效方式下都能暴露 ——
    判据写错（构造用例红不了）与现场形态变了（真实签名不再被识别）。
    """
    bad, _ = _limit_defaults(
        "@router.get('/records')\n"
        "async def list_records(limit: int = 50, db=Depends(get_db)):\n"
        "    ...\n",
        "execution.py",
    )
    assert len(bad) == 1 and "50" in bad[0]


# ==================== 4. 端到端：两个列表端点 ====================


async def test_records_endpoint_returns_the_page_envelope(paged_db):
    ids = await _seed_records(paged_db, 3)
    app = _app(paged_db, execution_api)
    body = (await _get(app, "/api/v1/execution/records")).json()

    assert set(body) == {"items", "total", "page", "page_size", "pages"}
    assert body["total"] == 3
    assert body["pages"] == 1
    assert [i["id"] for i in body["items"]] == list(reversed(ids))


async def test_records_endpoint_actually_honours_page_size(paged_db):
    """**原缺陷的直接回归锁。**

    铺开前这里是 ``limit: int = 50``，`?page_size=200` 被静默忽略 ——
    要 200 条实拿 50 条，且**没有任何迹象**。这条断言的就是"要多少给多少"
    （在不超过上限的前提下），它红了就说明参数名又一次与实现分家了。
    """
    await _seed_records(paged_db, 30)
    app = _app(paged_db, execution_api)

    got = (await _get(app, "/api/v1/execution/records", page=1, page_size=7)).json()
    assert len(got["items"]) == 7
    assert got["page_size"] == 7
    assert got["pages"] == ceil(30 / 7)


async def test_records_endpoint_pages_without_gaps_or_repeats(paged_db):
    """翻页**不重不漏**。审计那边靠 `id` tiebreaker 保证全序；
    执行记录的主键本身单调递增，全序天然成立 —— 这条是那个结论的实证。"""
    ids = await _seed_records(paged_db, 25)
    app = _app(paged_db, execution_api)

    seen: list[int] = []
    for page in (1, 2, 3):
        body = (await _get(app, "/api/v1/execution/records", page=page, page_size=10)).json()
        seen.extend(i["id"] for i in body["items"])
    assert seen == list(reversed(ids))


async def test_records_endpoint_clamps_page_size_instead_of_422(paged_db):
    """读接口对客户端宽容：要 100 万条就给 200 条，并把实情写在 `page_size` 里。"""
    await _seed_records(paged_db, 5)
    app = _app(paged_db, execution_api)
    res = await _get(app, "/api/v1/execution/records", page_size=1_000_000)
    assert res.status_code == 200
    assert res.json()["page_size"] == MAX_PAGE_SIZE


async def test_records_endpoint_returns_an_empty_page_past_the_end(paged_db):
    """越界页不报 404：翻到最后一页后又删了几条，用户再点"下一页"就会越界，
    报 404 比空列表更让人困惑。`total` 照给，前端据此把页码拉回来。"""
    await _seed_records(paged_db, 3)
    app = _app(paged_db, execution_api)
    body = (await _get(app, "/api/v1/execution/records", page=99, page_size=10)).json()
    assert body["items"] == []
    assert body["total"] == 3


async def test_reports_endpoint_returns_the_page_envelope(paged_db):
    records = await _seed_records(paged_db, 1)
    for i in range(3):
        paged_db.add(
            ReportRow(
                record_id=records[0],
                report_type="json",
                summary=f'{{"name": "报告-{i}", "total": 3, "passed": 3}}',
            )
        )
    await paged_db.commit()

    app = _app(paged_db, reports_api)
    body = (await _get(app, "/api/v1/reports", page=1, page_size=2)).json()

    assert set(body) == {"items", "total", "page", "page_size", "pages"}
    assert body["total"] == 3
    assert len(body["items"]) == 2
    assert body["items"][0]["name"] == "报告-2"  # id DESC
    assert body["items"][0]["record_exists"] is True


async def test_reports_endpoint_flags_orphans_on_the_current_page_only(paged_db):
    """`record_exists` 是"它对应的执行记录还在不在"。

    造一条孤儿报告（`record_id` 指向不存在的记录）与一条正常报告，
    断言**逐条**正确 —— 而不是"整页都为 True"。后者会在只有孤儿时也全绿：
    判据一旦退化成"有没有查过"，孤儿就被说成健在。
    """
    alive = await _seed_records(paged_db, 1)
    paged_db.add(ReportRow(record_id=alive[0], report_type="json", summary="{}"))
    paged_db.add(ReportRow(record_id=999_999, report_type="json", summary="{}"))
    await paged_db.commit()

    app = _app(paged_db, reports_api)
    items = (await _get(app, "/api/v1/reports")).json()["items"]
    by_record = {i["record_id"]: i["record_exists"] for i in items}
    assert by_record == {alive[0]: True, 999_999: False}


async def test_dashboard_recent_executions_refuses_an_absurd_limit(paged_db):
    """仪表盘卡片也走上限收口：`?limit=999999999` 原先会把整张表读进内存。
    现在由 FastAPI 直接 422（超出 `le`），而不是"静默截断到 8 条"——
    静默截断正是本组要消灭的那种行为。"""
    from app.api.v1 import dashboard as dashboard_api

    app = _app(paged_db, dashboard_api)
    assert (await _get(app, "/api/v1/dashboard/recent-executions", limit=999_999_999)).status_code == 422
    assert (await _get(app, "/api/v1/dashboard/recent-executions", limit=0)).status_code == 422
    assert (await _get(app, "/api/v1/dashboard/recent-executions", limit=8)).status_code == 200


async def test_dashboard_perf_summary_keeps_its_own_tighter_cap(paged_db):
    """`perf-summary` 的 `maximum=20` 是**显式保留的原有口径**。

    原先它手写 `limit = max(1, min(limit, 20))` —— 那是"上限"这件事在本仓的
    第三份实现。收口后行为必须逐字不变，所以这条既断上限是 20（不是 `MAX_RECENT`），
    也断 20 本身仍然放行。
    """
    from app.api.v1 import dashboard as dashboard_api

    app = _app(paged_db, dashboard_api)
    assert (await _get(app, "/api/v1/dashboard/perf-summary", limit=21)).status_code == 422
    assert (await _get(app, "/api/v1/dashboard/perf-summary", limit=20)).status_code == 200


# ==================== 5. 跨端对齐：前端的档位不能超出后端的上限 ====================
#
# 沿用 `conftest.permission_vocabulary` 那套做法：**后端测试解析前端源码**，
# 而不是在前端测试里 import 后端。理由是"唯一权威来源在后端"——
# 上限、默认值都是后端定的（前端只是必须发一个默认值才发得出第一次请求），
# 所以由后端来断言"前端抄对了"方向才对。
#
# 反过来（前端测试去读 Python 文件）会让前端在"后端目录不存在"的部署形态下挂掉，
# 而本仓明确支持后端脱离前端单独部署（见 `permission_vocabulary` 的注释）。

FRONTEND_SRC = Path(__file__).resolve().parents[2] / "frontend" / "src"
UI_INDEX = FRONTEND_SRC / "components" / "ui" / "index.tsx"
SWR_TS = FRONTEND_SRC / "lib" / "swr.ts"


def _skip_without_frontend() -> None:
    if not UI_INDEX.exists() or not SWR_TS.exists():
        pytest.skip("前端目录不存在（后端可脱离前端单独部署）")


def test_frontend_page_size_options_stay_within_the_backend_cap():
    """前端「每页条数」的候选档位必须都 ≤ `MAX_PAGE_SIZE`。

    给出后端给不了的档位（如 500）时，后端**静默截断**到 200，而前端是按 500 算
    "共几页"的 —— 页码与内容对不上，且这个错只在用户真去选那个档位时才出现。
    """
    _skip_without_frontend()
    import re

    src = UI_INDEX.read_text(encoding="utf-8")
    m = re.search(r"PAGE_SIZE_OPTIONS\s*=\s*\[([^\]]*)\]", src)
    assert m, "没在 ui/index.tsx 里找到 PAGE_SIZE_OPTIONS —— 守卫的判据已失效，别当成通过"
    options = [int(x) for x in re.findall(r"\d+", m.group(1))]
    assert options, "PAGE_SIZE_OPTIONS 解析出空列表"
    assert max(options) <= MAX_PAGE_SIZE, (
        f"前端给了后端给不了的档位 {max(options)}（上限 {MAX_PAGE_SIZE}），"
        "后端会静默截断而前端按原值算页数"
    )


def test_frontend_default_page_size_matches_the_backend():
    """前端默认每页条数必须与后端 `DEFAULT_PAGE_SIZE` 一致。

    不一致不会报错，只会让"第一次打开的列表"显示条数与"选了默认档位之后"不同 ——
    用户看到的数字变了而没做任何操作。
    """
    _skip_without_frontend()
    import re

    src = SWR_TS.read_text(encoding="utf-8")
    m = re.search(r"DEFAULT_PAGE_SIZE\s*=\s*(\d+)", src)
    assert m, "没在 lib/swr.ts 里找到 DEFAULT_PAGE_SIZE —— 守卫的判据已失效"
    assert int(m.group(1)) == DEFAULT_PAGE_SIZE


def test_frontend_default_page_size_is_an_offered_option():
    """默认值本身必须是档位之一。

    否则 `Pagination` 的 `<select>` 上没有任何 option 与当前 `value` 匹配，
    浏览器会**静默显示第一个选项**（50），而实际每页是 20 —— 界面在说假话。
    """
    _skip_without_frontend()
    import re

    ui_src = UI_INDEX.read_text(encoding="utf-8")
    m = re.search(r"PAGE_SIZE_OPTIONS\s*=\s*\[([^\]]*)\]", ui_src)
    assert m
    options = [int(x) for x in re.findall(r"\d+", m.group(1))]

    swr_src = SWR_TS.read_text(encoding="utf-8")
    default = int(re.search(r"DEFAULT_PAGE_SIZE\s*=\s*(\d+)", swr_src).group(1))
    assert default in options, f"默认值 {default} 不在档位 {options} 里"


def test_the_cross_checks_would_notice_a_bad_option():
    """**判据变异**：把 500 塞进档位表，解析必须能算出 500 并判它超上限。

    上面三条都建立在"正则能从源码里抠出数字"上。抠不出来时它们会
    `assert m` 红（好），但抠出来的是**错的东西**时它们会绿 —— 所以这里
    用一份合成的源码证明解析与比较都是活的。
    """
    import re

    synthetic = "export const PAGE_SIZE_OPTIONS = [20, 50, 100, 500] as const;"
    m = re.search(r"PAGE_SIZE_OPTIONS\s*=\s*\[([^\]]*)\]", synthetic)
    assert m
    options = [int(x) for x in re.findall(r"\d+", m.group(1))]
    assert options == [20, 50, 100, 500]
    assert max(options) > MAX_PAGE_SIZE
