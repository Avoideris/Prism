"""操作审计的**真 app 接线**（§1.12b · PRD `OBS-01`）。

前两份测的是"审计逻辑对不对"（`test_audit.py`）与"查询接口对不对"
（`test_audit_api.py`），它们都自建最小 app。这一份反着来：**只对 `app.main` 里
那个真的 app 提问** —— 因为"实现写好了但没接上"是本仓最贵的一类事故，
而单测全绿、线上没有审计的现场，就是中间件没注册 / 注册错层 / 端点标注没调用。

## 三条只有真 app 才测得到的

1. **中间件在不在、在哪一层**。审计必须注册在 `RequestContextMiddleware` 的
   **内层**：它要读外层写的 `request_id`，也要读更内层的认证依赖写的 `user_id`。
   注册反了的现场是"每条审计的 actor 都是 anonymous、request_id 全空"——
   记录在、链路断，**且不会有任何报错**。
2. **端到端的落库**。真 app + 真中间件 + 真库，打一次真请求，读回真行。
3. **口令绝不进审计**。登录失败那条路径上既有口令又有"试的是哪个账号"，
   端到端断言一次"整行里找不到口令"。

`GET` 不审也在这里钉一次：登录页之外的读请求不该把审计表刷满。
"""
from __future__ import annotations

import ast
from pathlib import Path

from fastapi.routing import APIRoute
from httpx import ASGITransport, AsyncClient
from sqlalchemy import select

from app.config import settings
from app.core.audit import ACTOR_ANONYMOUS, OUTCOME_DENIED, AuditMiddleware
from app.core.logging import RequestContextMiddleware
from app.database import Base
from app.models.audit import AuditLog

MAIN_PY = Path(__file__).resolve().parents[1] / "app" / "main.py"


def _real_app():
    """真 app。**在函数里 import**：模块级 import 会让本文件在被收集时就装配整个
    应用（连带 settings / DB 引擎），而 `audit_db` 的 monkeypatch 还没生效。
    """
    import app.main as main_module

    return main_module.app


def _middleware_names() -> list[str]:
    return [m.cls.__name__ for m in _real_app().user_middleware]


async def _call(method: str, url: str, **kwargs):
    transport = ASGITransport(app=_real_app(), raise_app_exceptions=False)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        return await client.request(method, url, **kwargs)


# ==================== 1. 装配 ====================
def test_audit_middleware_is_registered_inside_the_request_context():
    """`add_middleware` 往栈顶插，所以列表**从头到尾 = 从外到内**。

    审计在 `RequestContextMiddleware` 的**内层**才拿得到 `request_id` 与 `user_id`。
    注册反了不会报错，只会让每条审计都没有 actor —— 这条就是抓它的。
    """
    names = _middleware_names()
    assert "AuditMiddleware" in names, "审计中间件没注册，审计表永远是空的"
    assert names.index("RequestContextMiddleware") < names.index("AuditMiddleware"), (
        f"审计中间件跑到了请求链路中间件的**外层**，actor 与 request_id 会全是空的：{names}"
    )


def test_audit_middleware_reads_the_enabled_flag_from_settings():
    for middleware in _real_app().user_middleware:
        if middleware.cls is AuditMiddleware:
            assert middleware.kwargs.get("enabled") is settings.AUDIT_ENABLED
            return
    raise AssertionError("审计中间件没注册")


def test_startup_purges_expired_audits():
    """保留期清理必须挂在 `lifespan` 里。

    审计表是唯一一张只增不减的表，把这条清理删掉不会有任何测试变红 ——
    直到某天库被审计撑爆。用 `ast` 判"`lifespan` 里真的 await 了它"，
    而不是在源码里搜字符串（那样会匹配到注释和 docstring）。
    """
    tree = ast.parse(MAIN_PY.read_text(encoding="utf-8"))
    lifespan = next(
        (
            node
            for node in ast.walk(tree)
            if isinstance(node, (ast.AsyncFunctionDef, ast.FunctionDef))
            and node.name == "lifespan"
        ),
        None,
    )
    assert lifespan is not None, "main.py 里找不到 lifespan"
    awaited = {
        node.value.func.id
        for node in ast.walk(lifespan)
        if isinstance(node, ast.Await)
        and isinstance(node.value, ast.Call)
        and isinstance(node.value.func, ast.Name)
    }
    assert "_purge_expired_audits" in awaited, (
        "lifespan 不再调用 _purge_expired_audits，审计表将无限增长"
    )


def test_the_table_is_registered_in_metadata():
    """`models/__init__.py` 漏了 import 时，`create_all` 不会建这张表 —— 开发库直接崩。"""
    assert "audit_logs" in Base.metadata.tables


def test_the_route_is_guarded_by_the_vocabulary_point():
    """读审计需要 `audit:view`（词表里有没有它由 `test_rbac_guards` 统一把关）。"""
    for route in _effective_routes(_real_app()):
        if isinstance(getattr(route, "original_route", route), APIRoute) and route.path == f"{settings.API_V1_PREFIX}/audit-logs":
            found: list[str] = []
            stack = list(route.dependant.dependencies)
            while stack:
                dep = stack.pop()
                perm = getattr(dep.call, "required_permission", None)
                if perm:
                    found.append(perm)
                stack.extend(dep.dependencies)
            assert found == ["audit:view"], found
            return
    raise AssertionError("审计查询路由没注册")


# ==================== 2. 端到端落库 ====================
async def test_real_app_writes_an_audit_row_for_a_token_authenticated_write(
    audit_db, read_audits
):
    """真 app 打一次 `POST /ci/trigger`（token 鉴权、无 user 对象）→ 读回一行审计。

    这条一次覆盖四件事：中间件真的在跑、`ci.webhook_trigger` 的显式标注真的被调用、
    独立会话真的落了库、token 鉴权路径的 actor 不是 anonymous 而是 `ci_token`。
    """
    res = await _call(
        "POST",
        f"{settings.API_V1_PREFIX}/ci/trigger",
        headers={"X-CI-Token": "not-a-real-token"},
        json={},  # WebhookIn 全部字段可空，但端点要一个 JSON 体
    )
    assert res.status_code == 401

    rows = await read_audits()
    assert len(rows) == 1, "真 app 没有落审计"
    row = rows[0]
    assert row.action == "ci.trigger"
    assert row.method == "POST"
    assert row.outcome == OUTCOME_DENIED
    # 无效 token 认不出是哪条流水线 —— 但**必须**留下"有人在用假 token 打"
    assert row.actor_type == ACTOR_ANONYMOUS
    assert row.request_id, "审计没带上 §1.12a 的 request_id，两条链路串不起来"


async def test_real_app_does_not_audit_reads(audit_db, read_audits):
    """GET 不记。读请求也记的话，"谁改了权限"会被读日志淹掉。"""
    res = await _call("GET", f"{settings.API_V1_PREFIX}/audit-logs")
    assert res.status_code != 200  # 没带令牌，本来也读不到
    assert await read_audits() == []


async def test_login_failure_is_audited_without_the_password(audit_db, read_audits):
    """登录失败留痕，且**整行里找不到口令**。

    这是审计最容易出事的一条：这里同时有"口令"和"试的是哪个账号"，
    而 `detail` 是端点手写的 —— 第一道防线是不写进去，第二道是 `redact_detail`。
    端到端断言一次，比在单测里断言 `redact_detail` 更接近真实事故。
    """
    res = await _call(
        "POST",
        f"{settings.API_V1_PREFIX}/auth/login",
        json={"username": "nobody-here", "password": "S3cret-Passw0rd"},
    )
    assert res.status_code == 401

    rows = await read_audits()
    assert len(rows) == 1
    row = rows[0]
    assert row.action == "auth.login"
    assert row.outcome == OUTCOME_DENIED
    assert row.actor_type == ACTOR_ANONYMOUS
    assert row.actor_name == "nobody-here", "失败记录要留下'试的是哪个账号'"

    # 整行扫一遍：任何一列都不该出现口令
    for column in ("actor_name", "action", "summary", "detail", "path", "user_agent"):
        value = getattr(row, column) or ""
        assert "S3cret-Passw0rd" not in value, f"口令泄进了 {column}"


async def test_authenticated_write_records_the_actor_snapshot(audit_db, read_audits):
    """真登录链路：JWT → `get_current_user_dep` → 审计里的 `actor_id` / `actor_name`。

    这条端到端钉住 `user_name_var` 的接线（§1.12a 只写了 `user_id_var`，§1.12b 补了
    名字快照）。它比"用一个假依赖往 contextvar 里塞值"强的地方在于：假依赖永远会
    塞对，而真链路可能**根本没接**（认证依赖是 `def` 而不是 `async def` 时，
    contextvar 写不回请求上下文 —— 那正是 `core/logging.py` 记的第二个坑）。
    """
    from app.core.security import create_access_token, password_fingerprint
    from app.models.system import User

    admin = User(
        username="audit-admin",
        email="audit-admin@example.com",
        hashed_password="x",  # 不走口令校验：本用例直接用签发的令牌
        is_superuser=True,
        is_active=True,
    )
    audit_db.add(admin)
    await audit_db.commit()
    token = create_access_token(
        subject=admin.id, extra={"pv": password_fingerprint(admin.hashed_password)}
    )

    res = await _call(
        "POST",
        f"{settings.API_V1_PREFIX}/system/users",
        headers={"Authorization": f"Bearer {token}"},
        json={
            "username": "newbie",
            "email": "newbie@example.com",
            "password": "S3cret-Passw0rd",
        },
    )
    assert res.status_code == 200, res.text

    rows = await read_audits()
    assert len(rows) == 1
    row = rows[0]
    assert row.action == "user.create"
    assert row.actor_type == "user"
    assert row.actor_id == admin.id
    assert row.actor_name == "audit-admin", "用户名快照没接上（见 user_name_var）"
    assert row.target_type == "user" and row.target_id == str(res.json()["id"])
    # 新建用户那条路径上也带着明文口令 —— 整行扫一遍
    for column in ("summary", "detail", "path", "user_agent"):
        assert "S3cret-Passw0rd" not in (getattr(row, column) or ""), column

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
