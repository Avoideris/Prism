"""操作审计的核心语义（§1.12b · PRD `OBS-01`）。

改动前全仓**没有审计表**（36 张表里一张都没有）、没有写入钩子、没有查询接口：
"谁在什么时候改了权限 / 轮换了 CI token / 登录失败了"在库里查不到。这一组钉住
"记录这件事本身是对的"；查询面在 `test_audit_api.py`，真 app 接线在
`test_audit_wiring.py`。

## 四条不变量（每条都对应一类真实的退化）

1. **只记写方法**（`AUDIT_METHODS`）。GET 也记的话审计表会被读请求淹没，
   而"谁改了权限"恰恰要从这张表里捞。敏感的读由端点显式标注强制记录。
2. **没做成的请求更要记**。401/403/500 是审计里最该有的那几条（越权试探、
   校验不过的删除、崩掉的请求）。所以中间件在 `finally` 里写，
   且 `mark_audit` 在 `raise` **之前**调用同样生效 —— 它写的是 `scope["state"]`，
   不随异常回滚。
3. **业务回滚不能带走审计**。审计走独立会话；同事务的现场是"操作失败了所以没审计"，
   而那正是最需要审计的时刻。
4. **审计失败绝不反噬业务请求，但必须响亮**。静默吞掉 = 审计表空着、业务照跑、
   没人知道 —— 比没有审计更危险，因为你会以为它在记。

## 为什么用 `httpx.ASGITransport` 而不是 `TestClient`

`TestClient` 把请求丢进 portal 自己的事件循环里跑，而库夹具（`audit_db`）的
引擎是绑在**本测试的事件循环**上的 —— 跨循环用同一个 aiosqlite 引擎会炸。
`ASGITransport` 在同一条 task 上直连，既没有跨循环问题，`contextvars` 也是双向可见的。
"""
from __future__ import annotations

import logging

import pytest
from fastapi import Depends, FastAPI, Request
from httpx import ASGITransport, AsyncClient
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.audit import (
    ACTOR_ANONYMOUS,
    ACTOR_CI_TOKEN,
    ACTOR_USER,
    AUDIT_METHODS,
    OUTCOME_DENIED,
    OUTCOME_FAILURE,
    OUTCOME_SUCCESS,
    REDACTED,
    AuditMiddleware,
    mark_audit,
    outcome_of,
    purge_expired_audits,
    redact_detail,
)
from app.core.exceptions import ForbiddenError, register_exception_handlers
from app.core.logging import (
    RequestContextMiddleware,
    trace_id_var,
    user_id_var,
    user_name_var,
)
from app.database import get_db
from app.models.audit import AuditLog
from app.models.mixins import utcnow
from app.models.project import Project


class _Recorder:
    """假的审计 writer：把 entry 收进列表，不碰库。

    `raise_on_write` 用来验证不变量 4 —— 注入一个会抛的 writer，请求照样得成功。
    """

    def __init__(self) -> None:
        self.entries: list[dict] = []
        self.raise_on_write = False

    async def __call__(self, entry: dict) -> bool:
        if self.raise_on_write:
            raise RuntimeError("审计后端挂了")
        self.entries.append(entry)
        return True


def _app(recorder: _Recorder, *, with_context: bool = False, enabled: bool = True) -> FastAPI:
    """最小 app：每个端点只做一件事，便于断言"哪个方法被记了"。

    中间件注册顺序与 `main.py` 一致（先 Audit 再 RequestContext →
    `add_middleware` 往栈顶插，所以 RequestContext 在外层、Audit 在内层）。
    """
    app = FastAPI()
    register_exception_handlers(app)
    app.add_middleware(AuditMiddleware, writer=recorder, enabled=enabled)
    if with_context:
        app.add_middleware(RequestContextMiddleware)

    @app.post("/write")
    async def create_thing():
        return {"ok": True}

    @app.get("/read")
    async def read_thing():
        return {"ok": True}

    @app.post("/marked")
    async def update_thing(request: Request):
        mark_audit(
            request,
            action="user.create",
            target_type="user",
            target_id=3,
            summary="新建用户",
            # 敏感键：writer 拿到的 entry 里必须是 `***`（脱敏在端点侧就完成）
            detail={"password": "hunter2", "nested": {"api_key": "sk-x"}, "name": "n"},
        )
        return {"ok": True}

    @app.post("/denied")
    async def delete_thing(request: Request):
        mark_audit(request, action="user.delete", target_type="user", target_id=9)
        raise ForbiddenError("不给")

    @app.post("/boom")
    async def crash_thing():
        raise RuntimeError("炸了")

    @app.get("/export")
    async def export_report(request: Request):
        """GET + 显式标注 → 强制记录（敏感的读）。"""
        mark_audit(request, action="report.export", target_type="report", target_id=7)
        return {"ok": True}

    @app.post("/bulky")
    async def bulky_thing(request: Request):
        mark_audit(request, action="bulk.import", detail={"blob": "x" * 5000})
        return {"ok": True}

    return app


async def _call(app: FastAPI, method: str, url: str, *, raise_app_exceptions: bool = True):
    transport = ASGITransport(app=app, raise_app_exceptions=raise_app_exceptions)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        return await client.request(method, url)


@pytest.fixture(autouse=True)
def _clean_context():
    """每个用例前后把请求上下文的三个变量复位。

    `ASGITransport` 与测试跑在同一条 task 上，端点里 `set` 的值会**冒到测试上下文**里
    （这正是它比 `TestClient` 更适合测 contextvar 的原因，但会污染后续用例）。
    """
    tokens = (user_id_var.set(""), user_name_var.set(""), trace_id_var.set(""))
    yield
    for var, token in zip((user_id_var, user_name_var, trace_id_var), tokens):
        var.reset(token)


# ==================== 1. 纯函数：取值域与脱敏 ====================
def test_outcome_of_maps_status_codes():
    """`outcome` 列的唯一来源。2xx/3xx 成功；401/403 被拒；其余（含 429）失败。"""
    for code in (200, 201, 204, 302):
        assert outcome_of(code) == OUTCOME_SUCCESS, code
    for code in (401, 403):
        assert outcome_of(code) == OUTCOME_DENIED, code
    for code in (400, 404, 409, 422, 429, 500, 502):
        assert outcome_of(code) == OUTCOME_FAILURE, code


def test_redact_detail_masks_sensitive_keys_recursively():
    """按键名脱敏，且**递归** —— 嵌套里的口令一样要挡住。"""
    got = redact_detail(
        {
            "password": "hunter2",
            "api_key": "sk-x",
            "authorization": "Bearer y",
            "db": {"password": "pg", "host": "localhost"},
            "items": [{"token": "t1", "name": "a"}],
            "name": "n",
        }
    )
    assert got["password"] == REDACTED
    assert got["api_key"] == REDACTED
    assert got["authorization"] == REDACTED
    assert got["db"]["password"] == REDACTED
    assert got["db"]["host"] == "localhost"
    assert got["items"][0]["token"] == REDACTED
    assert got["items"][0]["name"] == "a"
    assert got["name"] == "n"


def test_redact_detail_does_not_over_match_short_words():
    """`author` 不能被误伤。

    敏感词表里刻意**没收** `auth` 这种过短的词：它会把 `author` 一起打成星号，
    而"作者是谁"这种字段被打码是纯损失（假阳性虽然安全，但会让审计读不出东西）。
    """
    got = redact_detail({"author": "alice", "username": "bob", "note": "ok"})
    assert got == {"author": "alice", "username": "bob", "note": "ok"}


def test_audit_methods_excludes_reads():
    """写方法才兜底。这条钉住"有人顺手把 GET 加进来"这个改动。"""
    assert AUDIT_METHODS == frozenset({"POST", "PUT", "PATCH", "DELETE"})
    assert "GET" not in AUDIT_METHODS and "HEAD" not in AUDIT_METHODS
    assert "OPTIONS" not in AUDIT_METHODS


# ==================== 2. 中间件的记录判据 ====================
async def test_write_methods_are_audited_and_reads_are_not():
    recorder = _Recorder()
    app = _app(recorder)
    await _call(app, "POST", "/write")
    await _call(app, "GET", "/read")
    assert [e["path"] for e in recorder.entries] == ["/write"]


async def test_explicit_mark_forces_a_read_to_be_audited():
    """显式标注把 GET 也纳入审计 —— 导出报告这类敏感的读必须留痕。"""
    recorder = _Recorder()
    app = _app(recorder)
    await _call(app, "GET", "/export")
    assert len(recorder.entries) == 1
    entry = recorder.entries[0]
    assert entry["method"] == "GET"
    assert entry["action"] == "report.export"
    assert entry["target_type"] == "report" and entry["target_id"] == "7"


async def test_disabled_middleware_records_nothing():
    recorder = _Recorder()
    app = _app(recorder, enabled=False)
    await _call(app, "POST", "/write")
    assert recorder.entries == []


async def test_non_http_scope_passes_through():
    """lifespan / websocket 不走审计（它们没有 method 与 status）。"""
    recorder = _Recorder()

    async def _inner(scope, receive, send):
        return None

    middleware = AuditMiddleware(_inner, writer=recorder)
    await middleware({"type": "lifespan"}, None, None)
    assert recorder.entries == []


# ==================== 3. 谁、做了什么、成没成 ====================
async def test_actor_comes_from_the_auth_context():
    """`user_id` / `user_name` 由认证依赖写进 contextvar，中间件在响应后读回来。"""
    recorder = _Recorder()
    app = _app(recorder, with_context=True)

    async def _auth() -> None:
        user_id_var.set("7")
        user_name_var.set("alice")

    @app.post("/authed", dependencies=[Depends(_auth)])
    async def authed_thing():
        return {"ok": True}

    await _call(app, "POST", "/authed")
    entry = recorder.entries[0]
    assert entry["actor_type"] == ACTOR_USER
    assert entry["actor_id"] == 7
    # 名字快照：用户改名/删号后这条记录仍读得懂
    assert entry["actor_name"] == "alice"


async def test_unauthenticated_write_is_recorded_as_anonymous():
    """没有 user 对象时**不能**留空 —— 空 actor 让"谁干的"彻底查不出来。"""
    recorder = _Recorder()
    await _call(_app(recorder), "POST", "/write")
    entry = recorder.entries[0]
    assert entry["actor_type"] == ACTOR_ANONYMOUS
    assert entry["actor_id"] is None


async def test_explicit_actor_overrides_the_context():
    """CI token 这类没有 user 对象的调用方，端点显式标 actor。"""
    recorder = _Recorder()
    app = _app(recorder, with_context=True)

    @app.post("/ci")
    async def ci_trigger(request: Request):
        mark_audit(
            request,
            action="ci.trigger",
            actor_type=ACTOR_CI_TOKEN,
            actor_name="流水线 A",
            target_type="ci_trigger",
            target_id=5,
        )
        return {"ok": True}

    await _call(app, "POST", "/ci")
    entry = recorder.entries[0]
    assert entry["actor_type"] == ACTOR_CI_TOKEN
    assert entry["actor_name"] == "流水线 A"
    assert entry["action"] == "ci.trigger"


async def test_action_falls_back_to_the_route_name():
    """端点没标注时用**路由函数名**兜底（代码里的语义名，不是拼出来的 URL）。"""
    recorder = _Recorder()
    await _call(_app(recorder), "POST", "/write")
    assert recorder.entries[0]["action"] == "create_thing"


async def test_mark_audit_before_raise_still_lands():
    """`raise` 之前的标注有效 —— "没做成"的操作正是最该留痕的那类。"""
    recorder = _Recorder()
    app = _app(recorder)
    res = await _call(app, "POST", "/denied")
    assert res.status_code == 403
    entry = recorder.entries[0]
    assert entry["action"] == "user.delete"
    assert entry["target_id"] == "9"
    assert entry["status_code"] == 403
    assert entry["outcome"] == OUTCOME_DENIED


async def test_unhandled_exception_is_recorded_as_failure():
    """中间件在 `finally` 里写：未捕获异常（500）也要留痕。"""
    recorder = _Recorder()
    app = _app(recorder)
    res = await _call(app, "POST", "/boom", raise_app_exceptions=False)
    assert res.status_code == 500
    assert recorder.entries[0]["status_code"] == 500
    assert recorder.entries[0]["outcome"] == OUTCOME_FAILURE


async def test_detail_reaching_the_writer_is_already_redacted():
    """脱敏发生在**进 writer 之前**，不是查询时 —— 库里就不该有明文。"""
    recorder = _Recorder()
    await _call(_app(recorder), "POST", "/marked")
    detail = recorder.entries[0]["detail"]
    assert "hunter2" not in detail and "sk-x" not in detail
    assert REDACTED in detail
    assert '"name": "n"' in detail


async def test_request_id_is_carried_into_the_audit():
    """与 §1.12a 的请求链路对齐：一条审计能 grep 到那次请求的全部日志。"""
    recorder = _Recorder()
    app = _app(recorder, with_context=True)
    res = await _call(app, "POST", "/write")
    request_id = res.headers["X-Request-Id"]
    assert recorder.entries[0]["request_id"] == request_id
    assert request_id  # 不能是空串


async def test_detail_over_the_limit_becomes_a_marker_and_warns(caplog):
    """超限的 detail 整段换成标记 + WARNING，**不静默丢、也不留半截 JSON**。

    半截 JSON 会让查询侧 `json.loads` 抛错，把"少了一条信息"升级成"这个接口坏了"。
    """
    recorder = _Recorder()
    with caplog.at_level(logging.WARNING, logger="atp.audit"):
        await _call(_app(recorder), "POST", "/bulky")
    detail = recorder.entries[0]["detail"]
    assert '"_truncated": true' in detail
    assert len(detail) < 200
    assert "audit.detail_truncated" in [r.getMessage() for r in caplog.records]


# ==================== 4. 不变量：失败不反噬、回滚不带走 ====================
async def test_writer_failure_does_not_break_the_request_and_is_loud(caplog):
    """不变量 4：注入一个会抛的 writer，请求照样 200，但必须响亮留痕。

    静默吞掉的现场是"审计表空着、业务照跑、没人知道" —— 比没有审计更危险。
    """
    recorder = _Recorder()
    recorder.raise_on_write = True
    with caplog.at_level(logging.ERROR, logger="atp.audit"):
        res = await _call(_app(recorder), "POST", "/write")
    assert res.status_code == 200
    assert "audit.write_failed" in [r.getMessage() for r in caplog.records]


async def test_business_rollback_does_not_take_the_audit_with_it(audit_db, read_audits):
    """不变量 3：业务事务回滚，审计必须还在。

    这是"审计用独立会话"的核心证据。反过来（审计与业务同事务）的现场是
    "操作失败了所以没审计"，而失败的操作恰恰最需要审计。
    """
    from app.database import async_session_maker

    app = FastAPI()
    register_exception_handlers(app)
    app.add_middleware(AuditMiddleware)  # 真 writer，落真库

    @app.post("/biz")
    async def biz_thing(db: AsyncSession = Depends(get_db)):
        db.add(Project(name="会回滚的项目"))
        await db.flush()
        raise RuntimeError("业务炸了")

    res = await _call(app, "POST", "/biz", raise_app_exceptions=False)
    assert res.status_code == 500

    async with async_session_maker() as db:
        # 业务行被 `get_db` 的 except 分支回滚掉了
        assert await db.scalar(select(func.count()).select_from(Project)) == 0

    rows = await read_audits()
    assert len(rows) == 1, "审计没能独立于业务事务落库"
    assert rows[0].path == "/biz"
    assert rows[0].outcome == OUTCOME_FAILURE


async def test_stored_outcome_always_matches_outcome_of(audit_db, read_audits):
    """落库的 `outcome` 恒等于 `outcome_of(status_code)` —— 派生列不许漂移。

    这条是"`outcome` 不是第二份事实来源"的证据：有人手工塞一个别的值就会被抓。
    """
    app = FastAPI()
    register_exception_handlers(app)
    app.add_middleware(AuditMiddleware)

    @app.post("/ok")
    async def ok_thing():
        return {"ok": True}

    @app.post("/denied")
    async def denied_thing():
        raise ForbiddenError("不给")

    await _call(app, "POST", "/ok")
    await _call(app, "POST", "/denied")
    rows = await read_audits()
    assert {r.status_code for r in rows} == {200, 403}
    for row in rows:
        assert row.outcome == outcome_of(row.status_code)


async def test_purge_removes_only_expired_rows(audit_db, read_audits):
    """保留期清理只删过期的，且**返回删了几条**（启动流程要打出来）。"""
    from datetime import timedelta

    from app.database import async_session_maker

    now = utcnow()
    async with async_session_maker() as db:
        for age_days in (400, 200, 10):
            db.add(
                AuditLog(
                    created_at=now - timedelta(days=age_days),
                    actor_type=ACTOR_ANONYMOUS,
                    method="POST",
                    path=f"/old/{age_days}",
                    status_code=200,
                    outcome=OUTCOME_SUCCESS,
                )
            )
        await db.commit()

    assert await purge_expired_audits(180) == 2
    assert [r.path for r in await read_audits()] == ["/old/10"]


async def test_purge_is_off_when_retention_is_zero(audit_db, read_audits):
    """`AUDIT_RETENTION_DAYS = 0` = 永久保留。

    "要不要自动删审计数据"是部署方的决定，不能靠默认值悄悄发生 —— 所以 0 必须
    是"一行不删"，而不是"按某个隐式默认删"。
    """
    from datetime import timedelta

    from app.database import async_session_maker

    async with async_session_maker() as db:
        db.add(
            AuditLog(
                created_at=utcnow() - timedelta(days=9999),
                actor_type=ACTOR_ANONYMOUS,
                method="POST",
                path="/ancient",
                status_code=200,
                outcome=OUTCOME_SUCCESS,
            )
        )
        await db.commit()

    assert await purge_expired_audits(0) == 0
    assert len(await read_audits()) == 1
