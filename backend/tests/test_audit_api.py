"""操作审计查询接口（§1.12b · PRD `OBS-01`）。

`GET /api/v1/audit-logs` 是审计**唯一的读取面**。没有它，`audit_logs` 就是一张
只写不读的表 —— 要查只能自己连库敲 SQL，等于没有这个能力。

这一组钉住五件事：

1. **权限**：`audit:view`。审计里全是"谁改了权限 / 谁动了哪把钥匙"，
   读它本身是受控动作，无权者拿 403。
2. **分页是真的**：`total` / `pages` / `page_size` 三者自洽，翻页**不重不漏**。
   审计表只增不减，全量返回是迟早要炸的那种错。
3. **排序有全序**：`created_at DESC, id DESC`。只按时间排的话，同一秒的多行在
   `LIMIT/OFFSET` 下顺序不稳定 —— 翻页会重复出现某行、另一行永远看不到。
   第 4 条用例刻意把 `created_at` 全设成同一时刻来踩这个。
4. **过滤值拼错要响亮**（400 并列出合法值），不能静默返回空列表 ——
   否则用户会以为"这段时间没人越权"，而真相是"你把值拼错了"。
5. **路径子串过滤要转义 LIKE 通配符**：`/a_b` 不该把 `/axb` 一起捞出来。
"""
from __future__ import annotations

from datetime import timedelta

import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.v1 import audit as audit_api
from app.api.v1.auth import get_current_user_dep
from app.core.audit import (
    ACTOR_ANONYMOUS,
    ACTOR_CI_TOKEN,
    ACTOR_USER,
    OUTCOME_DENIED,
    OUTCOME_FAILURE,
    OUTCOME_SUCCESS,
)
from app.core.exceptions import register_exception_handlers
from app.database import get_db
from app.models.audit import AuditLog
from app.models.mixins import utcnow


class _Role:
    def __init__(self, permissions: str | None):
        self.permissions = permissions


class _User:
    def __init__(self, perms: str | None = None, *, superuser: bool = False):
        self.id = 1
        self.is_superuser = superuser
        self.roles = [_Role(perms)] if perms is not None else []


def _app(db: AsyncSession, user: _User) -> FastAPI:
    app = FastAPI()
    register_exception_handlers(app)
    app.include_router(audit_api.router, prefix="/api/v1")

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


async def _seed(db: AsyncSession, count: int, *, created_at=None, **overrides) -> list[int]:
    """插 `count` 条审计，返回它们的 id（升序）。"""
    ids: list[int] = []
    for i in range(count):
        row = AuditLog(
            created_at=created_at or utcnow(),
            actor_type=overrides.get("actor_type", ACTOR_USER),
            actor_id=overrides.get("actor_id", 1),
            actor_name=overrides.get("actor_name", "alice"),
            action=overrides.get("action", "user.create"),
            target_type=overrides.get("target_type", "user"),
            target_id=overrides.get("target_id", str(i)),
            method=overrides.get("method", "POST"),
            path=overrides.get("path", f"/api/v1/things/{i}"),
            status_code=overrides.get("status_code", 200),
            outcome=overrides.get("outcome", OUTCOME_SUCCESS),
            summary=overrides.get("summary"),
            detail=overrides.get("detail"),
            ip=overrides.get("ip", "127.0.0.1"),
            user_agent=overrides.get("user_agent", "pytest"),
            request_id=overrides.get("request_id"),
            duration_ms=1,
        )
        db.add(row)
        await db.flush()
        ids.append(row.id)
    await db.commit()
    return ids


# ==================== 1. 权限 ====================
async def test_without_the_permission_the_endpoint_refuses(audit_db):
    """无 `audit:view` 者拿 403 —— 审计的读取面不是"登录即可用"。"""
    app = _app(audit_db, _User("project:read"))
    res = await _get(app, "/api/v1/audit-logs")
    assert res.status_code == 403
    assert "audit:view" in res.json()["message"]


async def test_with_the_permission_it_returns_rows(audit_db):
    await _seed(audit_db, 2)
    app = _app(audit_db, _User("audit:view"))
    res = await _get(app, "/api/v1/audit-logs")
    assert res.status_code == 200
    assert len(res.json()["items"]) == 2


async def test_superuser_passes_without_the_point(audit_db):
    await _seed(audit_db, 1)
    app = _app(audit_db, _User(None, superuser=True))
    assert (await _get(app, "/api/v1/audit-logs")).status_code == 200


# ==================== 2. 分页 ====================
async def test_page_envelope_is_self_consistent(audit_db):
    await _seed(audit_db, 25)
    app = _app(audit_db, _User("audit:view"))
    body = (await _get(app, "/api/v1/audit-logs", page=2, page_size=10)).json()
    assert body["total"] == 25
    assert body["page"] == 2 and body["page_size"] == 10
    assert body["pages"] == 3  # ceil(25/10)：派生值的唯一计算点在 core/pagination
    assert len(body["items"]) == 10


async def test_empty_result_reports_zero_pages(audit_db):
    """"共 0 条、第 0 页"而不是"共 0 条、第 1 页" —— 后者自相矛盾。"""
    app = _app(audit_db, _User("audit:view"))
    body = (await _get(app, "/api/v1/audit-logs")).json()
    assert body == {"items": [], "total": 0, "page": 1, "page_size": 20, "pages": 0}


async def test_page_size_is_clamped_to_the_maximum(audit_db):
    """没有上限时 `?page_size=1000000` 就是一次内存放大攻击，而审计表最容易被这样拉。"""
    await _seed(audit_db, 3)
    app = _app(audit_db, _User("audit:view"))
    body = (await _get(app, "/api/v1/audit-logs", page_size=1000000)).json()
    assert body["page_size"] == 200
    assert body["pages"] == 1


async def test_paging_through_does_not_duplicate_or_skip_rows(audit_db):
    """翻页不重不漏 —— **但这条在 SQLite 上抓不到"缺 tiebreaker"**。

    所有行的 `created_at` 刻意设成同一时刻。理论上没有全序时 `LIMIT/OFFSET` 会重叠/丢行，
    但实测（变异：删掉 `AuditLog.id.desc()`）**这条依然全绿** —— SQLite 对同值行
    恰好返回稳定的顺序（同一条查询计划）。SQL 标准并不保证这一点，换个引擎
    （本仓支持 MySQL）或换个计划就会开始重复/漏行。

    所以真正的判据是下一条：直接抓发出去的 SQL。这一条留着是因为它同时锁住了
    "翻页端点确实按页返回、`total` 自洽"这些**当前就能观测**的性质。
    """
    same_moment = utcnow()
    ids = await _seed(audit_db, 25, created_at=same_moment)
    app = _app(audit_db, _User("audit:view"))

    seen: list[int] = []
    for page in (1, 2, 3):
        body = (await _get(app, "/api/v1/audit-logs", page=page, page_size=10)).json()
        seen.extend(item["id"] for item in body["items"])

    assert len(seen) == len(set(seen)) == 25, "翻页出现重复或丢失"
    assert set(seen) == set(ids)


async def test_the_order_by_has_a_total_order_tiebreaker(audit_db):
    """`ORDER BY created_at DESC, id DESC` —— **`id` 必须真的出现在发出去的 SQL 里**。

    这条是上一条抓不到的那一半（原因见上）。判据落在编译后的语句上，而不是
    "翻页结果看着对"：同值行的相对顺序是引擎的自由，SQLite 现在恰好稳、不代表换了
    MySQL 还稳，而审计表恰恰是本仓最可能被搬到 MySQL 的那种表（只增不减、数据量大）。

    `before_cursor_execute` 抓的是**真正执行的** SQL —— 不是把路由里的
    `order_by(...)` 再抄一遍（抄的那份是第二个来源，路由改了它不跟着动）。
    """
    from sqlalchemy import event

    captured: list[str] = []

    def _capture(conn, cursor, statement, parameters, context, executemany):
        captured.append(statement)

    engine = audit_db.bind.sync_engine
    event.listen(engine, "before_cursor_execute", _capture)
    try:
        await _seed(audit_db, 1)
        app = _app(audit_db, _User("audit:view"))
        await _get(app, "/api/v1/audit-logs")
    finally:
        event.remove(engine, "before_cursor_execute", _capture)

    selects = [s for s in captured if "FROM audit_logs" in s and "ORDER BY" in s]
    assert selects, "没抓到审计列表的查询语句"
    order_by = selects[-1].split("ORDER BY", 1)[1]
    assert "audit_logs.created_at DESC" in order_by
    assert "audit_logs.id DESC" in order_by, f"ORDER BY 缺少全序 tiebreaker：{order_by}"


async def test_newest_first(audit_db):
    ids = await _seed(audit_db, 3)
    app = _app(audit_db, _User("audit:view"))
    body = (await _get(app, "/api/v1/audit-logs")).json()
    assert [i["id"] for i in body["items"]] == list(reversed(ids))


async def test_page_beyond_the_end_is_an_empty_page_not_an_error(audit_db):
    """翻到最后一页后又删了几条 —— 报 404 比空列表更让人困惑。"""
    await _seed(audit_db, 3)
    app = _app(audit_db, _User("audit:view"))
    res = await _get(app, "/api/v1/audit-logs", page=99, page_size=10)
    assert res.status_code == 200
    body = res.json()
    assert body["items"] == [] and body["total"] == 3


# ==================== 3. 过滤 ====================
async def test_filters_by_actor_action_outcome_and_target(audit_db):
    await _seed(audit_db, 2, actor_type=ACTOR_USER, actor_id=7, action="user.create")
    await _seed(audit_db, 1, actor_type=ACTOR_CI_TOKEN, actor_id=None, action="ci.trigger",
                target_type="ci_trigger", target_id="5", outcome=OUTCOME_FAILURE)
    await _seed(audit_db, 1, actor_type=ACTOR_ANONYMOUS, actor_id=None, action="auth.login",
                outcome=OUTCOME_DENIED)
    app = _app(audit_db, _User("audit:view"))

    async def total(**params) -> int:
        return (await _get(app, "/api/v1/audit-logs", **params)).json()["total"]

    assert await total(actor_type=ACTOR_CI_TOKEN) == 1
    assert await total(actor_id=7) == 2
    assert await total(action="user.create") == 2
    assert await total(target_type="ci_trigger", target_id="5") == 1
    assert await total(outcome=OUTCOME_DENIED) == 1
    assert await total(method="post") == 4  # 方法大小写不敏感
    assert await total(request_id="nope") == 0


async def test_path_filter_escapes_like_wildcards(audit_db):
    """`/a_b` 里的 `_` 在 LIKE 里是通配符 —— 不转义就会把 `/axb` 一起捞出来。"""
    await _seed(audit_db, 1, path="/api/v1/a_b")
    await _seed(audit_db, 1, path="/api/v1/axb")
    app = _app(audit_db, _User("audit:view"))
    body = (await _get(app, "/api/v1/audit-logs", path="/a_b")).json()
    assert [i["path"] for i in body["items"]] == ["/api/v1/a_b"]


async def test_request_id_filter_returns_one_requests_rows(audit_db):
    """一次请求可能有多条（重试/嵌套），按 request_id 取回来做全链路复盘。"""
    await _seed(audit_db, 2, request_id="abc123")
    await _seed(audit_db, 1, request_id="other")
    app = _app(audit_db, _User("audit:view"))
    body = (await _get(app, "/api/v1/audit-logs", request_id="abc123")).json()
    assert body["total"] == 2


async def test_time_range_filter(audit_db):
    now = utcnow()
    await _seed(audit_db, 1, created_at=now - timedelta(days=10))
    await _seed(audit_db, 1, created_at=now - timedelta(hours=1))
    app = _app(audit_db, _User("audit:view"))

    recent = (
        await _get(
            app,
            "/api/v1/audit-logs",
            start=(now - timedelta(days=1)).isoformat(),
        )
    ).json()
    assert recent["total"] == 1

    older = (
        await _get(app, "/api/v1/audit-logs", end=(now - timedelta(days=1)).isoformat())
    ).json()
    assert older["total"] == 1


@pytest.mark.parametrize(
    "params",
    [{"outcome": "denyed"}, {"actor_type": "usr"}, {"outcome": "SUCCESS"}],
)
async def test_a_misspelled_filter_value_is_rejected_loudly(audit_db, params):
    """拼错的值**不能**静默返回空列表 —— 那会让人以为"这段时间没人越权"。"""
    await _seed(audit_db, 1)
    app = _app(audit_db, _User("audit:view"))
    res = await _get(app, "/api/v1/audit-logs", **params)
    assert res.status_code == 400
    assert "只接受" in res.json()["message"]


# ==================== 6. 空串过滤值 = "不筛"（§1.12e）====================
def test_blank_to_none_treats_only_empty_as_absent():
    """单元面：只有空串与 None 归一成 None，别的值原样过（含空格）。"""
    assert audit_api._blank_to_none("") is None
    assert audit_api._blank_to_none(None) is None
    assert audit_api._blank_to_none("POST") == "POST"
    # 空格是"值"不是"空"：用户真在筛选框里打了空格，那就是他要筛的东西。
    # 顺手 trim 会把筛选条件悄悄改掉（后端不做这层猜测，trim 由前端输入层负责）。
    assert audit_api._blank_to_none(" ") == " "


@pytest.mark.parametrize(
    "field",
    [
        "outcome",
        "actor_type",
        "method",
        "action",
        "path",
        "request_id",
        "target_type",
        "target_id",
    ],
)
async def test_a_blank_filter_value_does_not_narrow_the_result(audit_db, field):
    """`?field=`（参数给了、值留空）必须等价于"没传这个条件"。

    这是 §1.12e 侦察时发现的真缺陷：`?action=` 在 FastAPI 里拿到的是**空串而不是
    None**，于是拼出 `WHERE action = ''` —— **静默返回空列表**。审计页上用户会把它
    读成"这段时间没人做过这个动作"，而真相只是筛选框留空了。审计页的误读代价尤其高：
    看到"零条越权"就放心了。

    带取值域校验的两个（`outcome` / `actor_type`）更早暴露：直接 400，
    报文是「只接受 [...] 之一，收到 ''」—— 用户看到的是"这个值不合法"，
    而他的意思只是"这一项我没填"。
    """
    await _seed(audit_db, 3)
    app = _app(audit_db, _User("audit:view"))
    baseline = (await _get(app, "/api/v1/audit-logs")).json()
    blank = (await _get(app, "/api/v1/audit-logs", **{field: ""})).json()
    assert baseline["total"] == 3  # 先确认基线不是空的，否则下面等于在比两个 0
    assert blank["total"] == baseline["total"]


async def test_a_real_filter_value_still_narrows(audit_db):
    """反向锁：归一不能把**真值**也一起抹掉。

    没有这条的话，把 `list_audit_logs` 里的过滤条件整段删掉也能让上面那条全绿
    —— 那测的是"过滤没生效"，不是"空串不筛"。
    """
    await _seed(audit_db, 2, outcome=OUTCOME_SUCCESS)
    await _seed(audit_db, 1, outcome=OUTCOME_DENIED)
    app = _app(audit_db, _User("audit:view"))

    denied = (await _get(app, "/api/v1/audit-logs", outcome=OUTCOME_DENIED)).json()
    assert denied["total"] == 1
    assert denied["items"][0]["outcome"] == OUTCOME_DENIED

    # 空串与真值走同一条路，结果必须不同 —— 这才说明归一没有过度
    blank = (await _get(app, "/api/v1/audit-logs", outcome="")).json()
    assert blank["total"] == 3
