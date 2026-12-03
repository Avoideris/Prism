"""AI 调用计量查询接口（§1.12c 的读侧 · §1.12f）。

`GET /api/v1/ai/usage`（分页 + 过滤）与 `GET /api/v1/ai/usage/summary`（合计 + 分组）
是这四列 token **唯一的读取面**。没有它们，`chat_messages` 的用量只能连库敲 SQL ——
等于 §1.12c 白做了一半。

这一组钉住九件事：

1. **权限**：三条查询路由都挂 `ai:manage`（`/api/v1/ai` 是 §1.1b 的受管前缀），
   无权者 403。判据落在**路由依赖树**上，不是"源码里出现过这行字"。
2. **分页是真的**：`total` / `pages` / `page_size` 三者自洽；超上限截断不报 422；
   越界返回空页不报 404（读接口宽容）。
3. **排序有全序**：`created_at DESC, id DESC`。判据落在**真正执行的 SQL** 上
   （`before_cursor_execute`），不是把路由里的 `order_by` 再抄一遍。
4. **NULL 就是 NULL，绝不当 0**（模块 docstring ②）。这是本组最重要的一条：
   `total_tokens is None` 与 `== 0` 是两件事，前者可能是"没连上"或"计量有洞"。
5. **只统计 assistant 行**：user 行不参与（否则多出一片假 NULL）。
6. **空串过滤值 = 不筛**：`?provider=` 要回全部，不是回 0 条
   （`app.core.query` 的唯一来源，§1.12b 的教训）。
7. **汇总与列表口径一致**：同一筛选下 `summary.rows == list.total`；
   汇总覆盖**整个结果集**（不是当前页）；`gap_rows` 只数 `usage_note` 非空的行。
8. **按（供应商, 模型）分组**：`by_model` 里 `model=None` 的行**单列一组**，
   不并入任何已名模型（并入会让"对不上的量"消失在某个模型的数字里）；
   分组排序是全序：行数降序 → provider 升序 → model 升序。
9. **按天聚合**：`/usage/daily` 的 `day` 是 **UTC 日历日**字符串；跨日两行
   （哪怕只差两分钟）不落进同一天；空结果集返回 `[]` 而不是报错。
"""
from __future__ import annotations

import pytest
import pytest_asyncio
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from sqlalchemy import event
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

import app.models  # noqa: F401  注册全部模型，否则建表时 FK 找不到目标表
from app.api.v1.ai import usage as usage_api
from app.api.v1.auth import get_current_user_dep
from app.core.exceptions import register_exception_handlers
from app.database import Base, get_db
from app.models.ai import ChatMessage, ChatSession
from app.models.system import User

URL = "/api/v1/ai/usage"
SUMMARY = "/api/v1/ai/usage/summary"
DAILY = "/api/v1/ai/usage/daily"


# ==================== 夹具 ====================
@pytest_asyncio.fixture
async def maker(tmp_path, monkeypatch):
    """文件库而非 `:memory:`：后者在 aiosqlite 下走 StaticPool，事务隔离是假的。"""
    url = f"sqlite+aiosqlite:///{tmp_path / 'usage.db'}"
    engine = create_async_engine(url)
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    m = async_sessionmaker(engine, expire_on_commit=False)
    monkeypatch.setattr("app.database.async_session_maker", m)
    yield m
    await engine.dispose()


@pytest_asyncio.fixture
async def db(maker):
    async with maker() as session:
        yield session


class _Role:
    def __init__(self, permissions: str | None):
        self.permissions = permissions


class _User:
    def __init__(self, perms: str | None = None, *, superuser: bool = False):
        self.id = 1
        self.is_superuser = superuser
        self.roles = [_Role(perms)] if perms is not None else []


def _app(db, user) -> FastAPI:
    app = FastAPI()
    register_exception_handlers(app)
    # 子模块自建无前缀 router，这里按包聚合的方式挂 /ai（与 main.py 一致）。
    app.include_router(usage_api.router, prefix="/api/v1/ai")

    async def _override_db():
        yield db

    async def _override_user() -> _User:
        return user

    app.dependency_overrides[get_db] = _override_db
    app.dependency_overrides[get_current_user_dep] = _override_user
    return app


async def _get(app: FastAPI, url: str, **params):
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        return await client.get(url, params=params)


async def _seed_rows(db, rows: list[dict]) -> None:
    """造一个会话 + 一批消息。每行 `rows[i]` 是 `ChatMessage` 的字段覆盖。"""
    user = User(username="tester", email="t@example.com", hashed_password="x")
    db.add(user)
    await db.flush()
    session = ChatSession(title="计量会话", user_id=user.id)
    db.add(session)
    await db.flush()
    for r in rows:
        fields = {"role": "assistant", "content": "答"}
        fields.update(r)
        db.add(ChatMessage(session_id=session.id, **fields))
    await db.commit()


# ==================== 1. 权限 ====================
async def test_query_routes_carry_ai_usage(db):
    """判据落在**路由依赖树**上：受管前缀下不许有裸奔路由。

    抄"源码里出现过 `require_permission(\"ai:usage\")`"是判据的第二个来源 ——
    路由改了它不跟着动。这里直接问路由自己。（`/usage/export` 的同款钉子
    在 `test_export_csv.py`，这里只管三条查询路由。）
    """
    import app.main as main_module

    found: dict[str, list[str]] = {}
    for r in _effective_routes(main_module.app):
        if getattr(r, "path", "") not in (URL, SUMMARY, DAILY):
            continue
        perms: list[str] = []
        stack = list(r.dependant.dependencies)
        while stack:
            dep = stack.pop()
            perm = getattr(dep.call, "required_permission", None)
            if perm:
                perms.append(perm)
            stack.extend(dep.dependencies)
        found[r.path] = perms

    assert set(found) == {URL, SUMMARY, DAILY}, f"路由没注册上：{sorted(found)}"
    for path, perms in found.items():
        assert perms == ["ai:usage"], f"{path} 的权限点不对：{perms}"


async def test_without_the_permission_it_is_403(db):
    await _seed_rows(db, [{"total_tokens": 5}])
    app = _app(db, _User("some:other"))
    res = await _get(app, URL)
    assert res.status_code == 403


# ==================== 2. 分页 ====================
async def test_page_envelope_self_consistency(db):
    await _seed_rows(db, [{"total_tokens": i} for i in range(25)])
    app = _app(db, _User("ai:manage"))
    body = (await _get(app, URL, page=2, page_size=10)).json()

    assert set(body) == {"items", "total", "page", "page_size", "pages"}
    assert body["total"] == 25
    assert body["page"] == 2 and body["page_size"] == 10
    assert body["pages"] == 3
    assert len(body["items"]) == 10


async def test_page_size_over_the_cap_is_truncated_not_422(db):
    """上限必须存在（否则 `?page_size=1000000` 是内存放大攻击），但**截断不报错**。"""
    await _seed_rows(db, [{"total_tokens": 1}])
    app = _app(db, _User("ai:manage"))
    res = await _get(app, URL, page=1, page_size=100000)
    assert res.status_code == 200
    assert res.json()["page_size"] <= 200


async def test_page_beyond_the_end_is_an_empty_page_not_404(db):
    await _seed_rows(db, [{"total_tokens": 1}])
    app = _app(db, _User("ai:manage"))
    res = await _get(app, URL, page=99, page_size=10)
    assert res.status_code == 200
    body = res.json()
    assert body["items"] == [] and body["total"] == 1


async def test_paging_does_not_repeat_or_drop_rows(db):
    """同一时刻的多行也要翻页不重不漏 —— 靠 `id` 这个 tiebreaker。"""
    from app.models.mixins import utcnow

    same = utcnow()
    await _seed_rows(db, [{"total_tokens": 1, "created_at": same} for _ in range(25)])
    app = _app(db, _User("ai:manage"))
    seen: list[int] = []
    for page in (1, 2, 3):
        body = (await _get(app, URL, page=page, page_size=10)).json()
        seen.extend(i["id"] for i in body["items"])
    assert len(seen) == len(set(seen)) == 25


# ==================== 3. 排序全序（判据落在真正执行的 SQL）====================
async def test_order_by_has_a_total_order_in_the_compiled_sql(db):
    captured: list[str] = []

    def _capture(conn, cursor, statement, parameters, context, executemany):
        captured.append(statement)

    engine = db.bind.sync_engine
    event.listen(engine, "before_cursor_execute", _capture)
    try:
        await _seed_rows(db, [{"total_tokens": 1}])
        app = _app(db, _User("ai:manage"))
        await _get(app, URL)
    finally:
        event.remove(engine, "before_cursor_execute", _capture)

    selects = [s for s in captured if "FROM chat_messages" in s and "ORDER BY" in s]
    assert selects, "没抓到计量列表的查询语句"
    order_by = selects[-1].split("ORDER BY", 1)[1]
    assert "chat_messages.created_at DESC" in order_by
    assert "chat_messages.id DESC" in order_by, f"ORDER BY 缺少全序 tiebreaker：{order_by}"


# ==================== 4. NULL 与 0 是两件事 ====================
async def test_null_tokens_stay_null_never_zero(db):
    """**本组最重要的一条。**

    `total_tokens` 为 NULL 有两种成因：这轮压根没连上模型（正常），
    或连上了但上游没回 usage（**计量有洞**）。渲染成 0 会让两者与"真的用了 0 个"
    变成同一个数 —— 而这一列唯一的用途就是对账。

    变异方式：给 `ChatUsageOut` 的 token 字段加 `or 0`，或把类型改成 `int`（默认 0）。
    """
    await _seed_rows(
        db,
        [
            {"model": None, "provider": None},                      # 没连上
            {"model": "m", "provider": "openai", "usage_note": "上游未返回 usage"},
            {"model": "m", "provider": "openai", "total_tokens": 0},  # 真的是 0
        ],
    )
    app = _app(db, _User("ai:manage"))
    items = (await _get(app, URL)).json()["items"]
    by_id = {i["id"]: i for i in items}
    assert len(items) == 3

    nulls = [i for i in items if i["model"] is None]
    assert nulls and all(i["total_tokens"] is None for i in nulls), (
        "没连上的行必须是 None，不能是 0"
    )
    gaps = [i for i in items if i["usage_note"]]
    assert gaps and all(i["total_tokens"] is None for i in gaps), (
        "有洞的行必须是 None，不能是 0"
    )
    zeros = [i for i in items if i["total_tokens"] == 0]
    assert len(zeros) == 1 and zeros[0]["usage_note"] is None, (
        "真的是 0 的行才该是 0，且它不该带 usage_note"
    )
    assert by_id  # 用掉，避免"没断言"的错觉


# ==================== 5. 只统计 assistant ====================
async def test_user_rows_are_not_counted(db):
    await _seed_rows(
        db,
        [
            {"role": "user", "content": "问题"},
            {"role": "assistant", "content": "答", "total_tokens": 7},
        ],
    )
    app = _app(db, _User("ai:manage"))
    body = (await _get(app, URL)).json()
    assert body["total"] == 1, "user 行不该进计量列表（它永远没有 token）"
    assert body["items"][0]["total_tokens"] == 7


# ==================== 6. 空串过滤值 = 不筛 ====================
async def test_blank_filter_values_mean_no_filter(db):
    """`?provider=` 给的是**空串**不是 `None` —— 不归一会拼出 `WHERE provider = ''`
    静默返回空列表，用户以为"这段时间没有记录"。

    变异方式：把 `_conditions` 里的 `blank_to_none` 去掉。
    """
    await _seed_rows(
        db,
        [
            {"provider": "openai", "model": "m", "total_tokens": 3},
            {"provider": "claude", "model": "m", "total_tokens": 4},
        ],
    )
    app = _app(db, _User("ai:manage"))
    blank = await _get(app, URL, provider="", model="")
    assert blank.status_code == 200
    assert blank.json()["total"] == 2, "空串必须按'没传'处理"

    hit = await _get(app, URL, provider="openai")
    assert hit.json()["total"] == 1

    # 只有空白**不算**空串：那是用户真敲进去的字符。
    space = await _get(app, URL, provider=" ")
    assert space.json()["total"] == 0


async def test_gaps_filter_selects_only_rows_with_a_note(db):
    await _seed_rows(
        db,
        [
            {"model": "m", "provider": "openai", "total_tokens": 5},
            {"model": "m", "provider": "openai", "usage_note": "上游未返回 usage"},
        ],
    )
    app = _app(db, _User("ai:manage"))
    gaps = (await _get(app, URL, gaps="true")).json()
    assert gaps["total"] == 1 and gaps["items"][0]["usage_note"] == "上游未返回 usage"

    clean = (await _get(app, URL, gaps="false")).json()
    assert clean["total"] == 1 and clean["items"][0]["usage_note"] is None


# ==================== 7. 汇总 ====================
async def test_summary_shares_the_filters_and_covers_the_whole_result_set(db):
    """汇总**不是当前页的合计**：翻一页数就变的合计数没有意义。

    `gap_rows` 的判据刻意造了**三种行**，因为只有两种的话"数 note 非空"与
    "数 token 为空"会给出同一个数、判据就分不出对错（实测：变异 M6 一开始没被抓住）：
      - 25 行：有 token、无 note      → 两种定义都不算洞
      - 1 行：**没连上模型**（NULL token、无 note）→ 只有"数 NULL"会把它算成洞
      - 1 行：连上了但上游没给（note 非空）        → 两种定义都算洞
    """
    rows = [{"provider": "openai", "model": "m", "prompt_tokens": 1,
             "completion_tokens": 2, "total_tokens": 3} for _ in range(25)]
    rows.append({"provider": None, "model": None})                      # 没连上模型
    rows.append({"provider": "claude", "model": "m", "usage_note": "上游未返回 usage"})
    await _seed_rows(db, rows)
    app = _app(db, _User("ai:manage"))

    lst = (await _get(app, URL, page=1, page_size=10)).json()
    summary = (await _get(app, SUMMARY)).json()

    assert lst["total"] == 27
    assert summary["rows"] == lst["total"], "汇总与列表的筛选口径必须一致"
    assert summary["total_tokens"] == 75      # 25 × 3（NULL 行不参与 SUM）
    assert summary["prompt_tokens"] == 25
    assert summary["completion_tokens"] == 50
    assert summary["gap_rows"] == 1, (
        "gap_rows 只数 usage_note 非空的行 —— 没连上模型的行（NULL token、无 note）"
        "**不算洞**，把它算进去会让'计量有洞'这个数虚高"
    )

    # 筛选参数两个端点共用：带上 provider 后两边一起收窄。
    lst2 = (await _get(app, URL, provider="claude")).json()
    sum2 = (await _get(app, SUMMARY, provider="claude")).json()
    assert lst2["total"] == 1 and sum2["rows"] == 1 and sum2["gap_rows"] == 1


async def test_summary_groups_by_provider_with_a_stable_order(db):
    """分组排序规则：**行数降序 → 再按 provider 升序**。

    两个 provider 行数相同时（openai / claude 各 2 行）必须落到第二段判据上 ——
    只按行数排的话它们的相对顺序是引擎的自由，两次请求可能不同，
    界面上看起来像"数据变了"。所以这里刻意造一个**并列** + 一个**不并列**。
    """
    await _seed_rows(
        db,
        [
            {"provider": "openai", "model": "m", "total_tokens": 10},
            {"provider": "openai", "model": "m", "total_tokens": 10},
            {"provider": "claude", "model": "m", "total_tokens": 1},
            {"provider": "claude", "model": "m", "usage_note": "上游未返回 usage"},
            {"provider": "deepseek", "model": "m", "total_tokens": 5},
        ],
    )
    app = _app(db, _User("ai:manage"))
    body = (await _get(app, SUMMARY)).json()

    groups = {g["provider"]: g for g in body["by_provider"]}
    assert groups["openai"] == {
        "provider": "openai", "rows": 2, "total_tokens": 20, "gap_rows": 0
    }
    assert groups["claude"] == {
        "provider": "claude", "rows": 2, "total_tokens": 1, "gap_rows": 1
    }
    assert groups["deepseek"] == {
        "provider": "deepseek", "rows": 1, "total_tokens": 5, "gap_rows": 0
    }
    # 并列的两个（各 2 行）按名字升序 → claude 在 openai 前；1 行的排最后。
    assert [g["provider"] for g in body["by_provider"]] == [
        "claude", "openai", "deepseek"
    ], "分组顺序必须是确定的：行数降序，并列时按 provider 升序"
    assert body["rows"] == 5

    # 汇总也要挂权限。
    assert (await _get(_app(db, _User("some:other")), SUMMARY)).status_code == 403


@pytest.mark.parametrize("bad_page", ["0", "-1", "abc"])
async def test_invalid_page_is_rejected_loudly(db, bad_page):
    """`page` 非法要响亮报错（400/422），不能静默当成第 1 页 ——
    "我明明翻到第 3 页"与"其实还在第 1 页"分不出来是最难查的那种。"""
    await _seed_rows(db, [{"total_tokens": 1}])
    app = _app(db, _User("ai:manage"))
    res = await _get(app, URL, page=bad_page)
    assert res.status_code in (400, 422), res.text


# ==================== 8. 按（供应商, 模型）分组 ====================
async def test_summary_groups_by_model_with_null_model_as_own_group(db):
    """`model=None` 的行**单列一组** —— 并入已名模型会让"对不上的量"消失。

    排序全序：行数降序 → provider 升序 → model 升序。这里刻意造三个 1 行的
    并列组，逼第二、三段判据生效；NULL 在 SQLite / MySQL 的 ASC 下都排最前，
    所以 (None, None) 组落在并列组的最前面。
    """
    await _seed_rows(
        db,
        [
            {"provider": "openai", "model": "m", "prompt_tokens": 1,
             "completion_tokens": 2, "total_tokens": 3},
            {"provider": "openai", "model": "m", "prompt_tokens": 4,
             "completion_tokens": 5, "total_tokens": 9},
            {"provider": "openai", "model": "gpt-x", "total_tokens": 5},
            # 连上了但上游没回 usage → 计量有洞
            {"provider": "claude", "model": "m", "usage_note": "上游未返回 usage"},
            # 没连上：provider/model 全 NULL —— 单列一组，且**不算洞**
            {"provider": None, "model": None},
        ],
    )
    app = _app(db, _User("ai:manage"))
    body = (await _get(app, SUMMARY)).json()
    groups = {(g["provider"], g["model"]): g for g in body["by_model"]}

    assert len(groups) == 4, "None 组必须单列，不能并入任何已名模型"
    assert groups[("openai", "m")] == {
        "provider": "openai", "model": "m", "rows": 2,
        "prompt_tokens": 5, "completion_tokens": 7, "total_tokens": 12,
        "gap_rows": 0, "cost": 0.0,
    }
    assert groups[("claude", "m")]["gap_rows"] == 1
    none_group = groups[(None, None)]
    assert none_group["rows"] == 1 and none_group["gap_rows"] == 0, (
        "没连上的行（无 usage_note）不算洞 —— 算进去会让'计量有洞'虚高"
    )

    # 全序：2 行的排最前；三个 1 行组并列，按 (provider, model) 升序，
    # NULL 最前 → (None,None) → claude/m → openai/gpt-x。
    assert [(g["provider"], g["model"]) for g in body["by_model"]] == [
        ("openai", "m"), (None, None), ("claude", "m"), ("openai", "gpt-x"),
    ], "by_model 的顺序必须是确定的：行数降序，并列按 provider → model 升序"

    # 过滤条件与列表/汇总共用同一份：带上 provider 后 by_model 一起收窄。
    narrowed = (await _get(app, SUMMARY, provider="openai")).json()
    assert {(g["provider"], g["model"]) for g in narrowed["by_model"]} == {
        ("openai", "m"), ("openai", "gpt-x"),
    }


# ==================== 9. 按天聚合（UTC 日历日）====================
async def test_daily_aggregates_by_utc_calendar_day(db):
    """`day` 是 UTC 日历日：23:59 与 00:01 只差两分钟，但必须落进两天。

    user 行不参与（它永远没有 token，混进来只会多出假洞）。
    """
    from datetime import datetime
    await _seed_rows(
        db,
        [
            {"created_at": datetime(2026, 9, 1, 23, 59),
             "provider": "openai", "model": "m",
             "prompt_tokens": 4, "completion_tokens": 6, "total_tokens": 10},
            {"created_at": datetime(2026, 9, 2, 0, 1),
             "provider": "openai", "model": "m", "total_tokens": 5},
            {"created_at": datetime(2026, 9, 2, 12, 0),
             "provider": "openai", "model": "m", "usage_note": "上游未返回 usage"},
            {"role": "user", "content": "问题",
             "created_at": datetime(2026, 9, 2, 13, 0)},
        ],
    )
    app = _app(db, _User("ai:manage"))
    body = (await _get(app, DAILY)).json()

    assert [d["day"] for d in body] == ["2026-09-01", "2026-09-02"], (
        "跨 UTC 日的两行必须分开，且按天升序"
    )
    assert all(isinstance(d["day"], str) for d in body)
    assert body[0] == {
        "day": "2026-09-01", "rows": 1,
        "prompt_tokens": 4, "completion_tokens": 6, "total_tokens": 10,
        "gap_rows": 0, "cost": 0.0,
    }
    d2 = body[1]
    assert d2["rows"] == 2, "user 行不该进按天聚合（它永远没有 token）"
    assert d2["total_tokens"] == 5
    assert d2["gap_rows"] == 1
    assert d2["prompt_tokens"] == 0, (
        "当天有调用但行级没报 prompt → SUM 合计语义是 0，不是 NULL"
    )

    # 按天也要挂权限。
    assert (await _get(_app(db, _User("some:other")), DAILY)).status_code == 403


async def test_daily_with_no_matching_rows_is_an_empty_list(db):
    """筛选后一行都没有时返回 `[]` —— 读接口宽容，不能 404/500。"""
    await _seed_rows(db, [{"provider": "openai", "model": "m", "total_tokens": 1}])
    app = _app(db, _User("ai:manage"))
    body = (await _get(app, DAILY, provider="claude")).json()
    assert body == []


# ==================== 10. 首末日期（first_day / last_day） ====================
async def test_summary_first_last_day_follow_the_filters(db):
    """`first_day`/`last_day` 是当前筛选下最早/最晚有数据的 **UTC 日历日**。

    给前端时间窗的快捷段定界用（ccusage 适配轮）：窗口控件的 min/max 必须来自
    **数据本身**，不能用"今天"代替 —— 演示库停在 9 月 2 号的话，"近 7 天"该以
    9 月 2 号为锚，而不是以打开页面的那天为锚（否则老数据窗口里全是空白）。
    """
    from datetime import datetime
    await _seed_rows(
        db,
        [
            {"provider": "openai", "model": "m", "total_tokens": 1,
             "created_at": datetime(2026, 9, 1, 23, 59)},
            {"provider": "openai", "model": "m", "total_tokens": 1,
             "created_at": datetime(2026, 9, 2, 0, 1)},
            {"provider": "claude", "model": "m", "total_tokens": 1,
             "created_at": datetime(2026, 8, 20, 12, 0)},
        ],
    )
    app = _app(db, _User("ai:manage"))

    body = (await _get(app, SUMMARY)).json()
    assert body["first_day"] == "2026-08-20"
    assert body["last_day"] == "2026-09-02"

    # 与筛选共收窄：只看 openai 时，8 月 20 号那行（claude）不参与定界。
    narrowed = (await _get(app, SUMMARY, provider="openai")).json()
    assert narrowed["first_day"] == "2026-09-01"
    assert narrowed["last_day"] == "2026-09-02"


async def test_summary_first_last_day_are_null_on_empty_window(db):
    """空窗口：两个日期都是 `None`，不是 "None" 字符串、也不是某个默认值。"""
    await _seed_rows(db, [{"provider": "openai", "model": "m", "total_tokens": 1}])
    app = _app(db, _User("ai:manage"))
    body = (await _get(app, SUMMARY, provider="nonexistent")).json()
    assert body["rows"] == 0
    assert body["first_day"] is None and body["last_day"] is None

def _effective_routes(router):
    from types import SimpleNamespace
    router = getattr(router, "router", router)
    result = []
    for route in router.routes:
        if hasattr(route, "effective_route_contexts"):
            result.extend(
                SimpleNamespace(
                    path=context.path_format,
                    methods=context.methods,
                    dependant=context.dependant,
                    original_route=context.original_route,
                )
                for context in route.effective_route_contexts()
            )
        else:
            result.append(route)
    return result
