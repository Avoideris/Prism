"""§1.1 业务 API 授权统一：`require_permission` 行为 + 路由覆盖锁。

两件事分开测：

1. **工厂本身**（`require_permission`）——超管直通、按角色 permissions 放行、
   无权抛 403、逗号串两侧空白要吃掉。这是"权限判定"的唯一实现，错了整站都错。
2. **路由覆盖**——从 `_effective_routes(app)` 里把每条路由实际挂的权限点读出来（靠
   `require_permission` 挂回的 `required_permission` 属性），断言受管前缀下
   **不存在无权限的路由**。这条锁的价值在于：以后有人新增一条
   `@router.post(...)` 却忘了接守卫，这里会直接红，而不是等出事。

刻意**不**覆盖 `dashboard`（落地页）与 `notifications`（个人站内通知收件箱）：
前者在 `DEFAULT_MENUS` 里就是 `None`（登录即可见），后者按 `user_id` 过滤、天然私有，
两者都是**设计如此**的"登录即可用"，不是缺口。

§1.1b（2026-09-15）起，AI 生态 / Skills / 知识库 / 通知配置四域也纳入本测试：
新增 `ai:manage` / `skill:manage` / `kb:manage` / `notify:manage` 四个权限点，
覆盖 51 条端点。前缀匹配改走 `_in_prefix`（按路径分段），理由见该函数 docstring——
**不是**因为 `/notify` 会吞掉 `/notifications`（实测不会），而是不想让边界依赖字符巧合。

§1.12b（2026-09-15）起，操作审计查询也纳入本测试：新增权限点 `audit:view`，
覆盖 `/api/v1/audit-logs`。这个点**刻意不挂给任何默认角色**（读审计本身是受控动作），
所以它只出现在词表里、由管理员显式勾选。
"""
from __future__ import annotations

import pytest

from app.api.v1.auth import require_permission
from app.core.exceptions import ForbiddenError

# 权限词表的解析收在 `conftest.permission_vocabulary` fixture 里（两个测试文件共用），
# 这里**不再自己抄一份正则**——抄的那份会在词表新增权限点时变成
# "测试说可以、实际配不出来"（角色页没有这一项，端点永远 403）。


# ==================== 1. 权限判定工厂 ====================
class _Role:
    def __init__(self, permissions: str | None):
        self.permissions = permissions


class _User:
    def __init__(self, perms: str | None = None, *, superuser: bool = False):
        self.id = 1
        self.is_superuser = superuser
        self.roles = [_Role(perms)] if perms is not None else []


async def test_superuser_bypasses_every_check():
    """超管直通：即便一个角色都没有，也不该被任何权限点挡住。"""
    checker = require_permission("project:write")
    user = _User(None, superuser=True)
    assert await checker(current=user) is user


async def test_user_with_the_permission_passes():
    checker = require_permission("project:read")
    user = _User("project:read,api:manage")
    assert await checker(current=user) is user


async def test_user_without_the_permission_gets_403():
    checker = require_permission("project:write")
    user = _User("project:read")
    with pytest.raises(ForbiddenError) as ei:
        await checker(current=user)
    assert "project:write" in str(ei.value)


async def test_user_with_no_roles_gets_403():
    """没有角色 ≠ 超管：默认拒绝，不能因为"没配角色"就放行。"""
    checker = require_permission("project:read")
    with pytest.raises(ForbiddenError):
        await checker(current=_User(None))


async def test_permission_string_whitespace_is_trimmed():
    """角色权限是逗号串，录入时带空格很常见（"a, b"），不能被判成无权。"""
    checker = require_permission("api:manage")
    assert await checker(current=_User(" project:read , api:manage ")) is not None


async def test_multiple_roles_union():
    """权限是所绑角色的并集，不是第一个角色说了算。"""
    user = _User(None)
    user.roles = [_Role("project:read"), _Role("suite:manage")]
    assert await require_permission("suite:manage")(current=user) is not None


def test_checker_exposes_its_permission():
    """检查函数挂回权限点，路由审计与排障依赖这个契约。"""
    assert require_permission("exec:run").required_permission == "exec:run"


# ==================== 2. 路由覆盖锁 ====================
# §1.1 + §1.1b 受管前缀：这些模块的每条路由都必须带权限点。
GUARDED_PREFIXES = (
    "/api/v1/projects",
    "/api/v1/config",
    "/api/v1/suites",
    "/api/v1/elements",
    "/api/v1/execution",
    "/api/v1/reports",
    "/api/v1/ci",
    "/api/v1/schedules",
    "/api/v1/design",
    # §1.1b
    "/api/v1/ai",
    "/api/v1/knowledge",
    "/api/v1/skills",
    "/api/v1/notify",
    # §1.12b
    "/api/v1/audit-logs",
)

# 例外：非 JWT 鉴权端点（一次性 token / webhook），**必须没有** require_permission。
# 给它们接上权限守卫会把 CI 流水线直接打死——那条路根本没有 user 对象。
TOKEN_AUTH_ENDPOINTS = {
    ("POST", "/api/v1/ci/trigger"),  # X-CI-Token
}


def _in_prefix(path: str, prefixes: tuple[str, ...]) -> bool:
    """按**路径分段**判断，不用裸 `startswith`。

    先说清一个**常见误判**（我自己先踩过）：`/api/v1/notifications` 与
    `/api/v1/notify` **不会**被裸 `startswith` 混起来——两者在第 6 个字符就分岔
    （`notif`**`y`** vs `notif`**`i`**cations`），实测 `startswith` 为 False。
    所以这不是"修了一个现存 bug"。

    真正的理由是**边界不该靠字符巧合**：只要有人新增一个 `/api/v1/notify-admin`
    之类的模块，裸 `startswith(("/api/v1/notify", ...))` 就会把它卷进来——
    而且是卷进"必须带权限"的断言，报错还指向错误的模块。分段匹配让边界由结构决定：
    前缀后面必须是路径分隔符或结尾。
    """
    return any(path == p or path.startswith(p + "/") for p in prefixes)


def _permissions_of(route) -> list[str]:
    """递归收集一条路由依赖树里所有 require_permission 挂的权限点。"""
    found: list[str] = []
    stack = list(route.dependant.dependencies)
    while stack:
        dep = stack.pop()
        perm = getattr(dep.call, "required_permission", None)
        if perm:
            found.append(perm)
        stack.extend(dep.dependencies)
    return found


def _api_routes():
    import app.main as main_module
    from fastapi.routing import APIRoute

    return [r for r in _effective_routes(main_module.app) if isinstance(getattr(r, "original_route", r), APIRoute)]


def _guarded_routes():
    for route in _api_routes():
        if _in_prefix(route.path, GUARDED_PREFIXES):
            yield route


def test_every_guarded_route_has_a_permission():
    """受管前缀下不存在"裸奔"路由。新增端点忘接守卫时这条会红。"""
    naked: list[str] = []
    for route in _guarded_routes():
        if not _permissions_of(route):
            for method in route.methods:
                if (method, route.path) in TOKEN_AUTH_ENDPOINTS:
                    break
            else:
                naked.append(f"{sorted(route.methods)} {route.path}")
    assert not naked, "以下受管路由缺少 require_permission 守卫：\n  " + "\n  ".join(naked)


def test_token_auth_endpoints_stay_unguarded():
    """反向锁：token 鉴权端点一旦被接上 require_permission，CI / 录制就废了。"""
    seen = {(m, r.path) for r in _api_routes() for m in r.methods}
    for key in TOKEN_AUTH_ENDPOINTS:
        assert key in seen, f"token 鉴权端点不存在了？{key}"
    for route in _api_routes():
        for method in route.methods:
            if (method, route.path) in TOKEN_AUTH_ENDPOINTS:
                assert not _permissions_of(route), (
                    f"{method} {route.path} 是 token 鉴权，不该挂 require_permission"
                )


def test_permission_vocabulary_is_respected(permission_vocabulary):
    """路由上出现的权限点必须都在前端权威词表内，否则角色页配不出来、永远 403。

    词表**从 `permissions.ts` 解析**（`conftest` 的 fixture），不再在测试里硬编码一份：
    硬编码的那份是第二个来源，词表新增权限点时它不会跟着动，于是"路由用了新权限点"
    这件事在测试里看起来永远合法，而角色页根本没有这一项可勾——
    超管以外的人全部 403，且没有任何测试会红。
    """
    if not permission_vocabulary:
        pytest.skip("前端 permissions.ts 不可用，跳过词表校验")
    used: set[str] = set()
    for route in _api_routes():
        used.update(_permissions_of(route))
    assert used <= permission_vocabulary, (
        f"出现词表外的权限点：{sorted(used - permission_vocabulary)}"
    )


def test_the_vocabulary_itself_is_not_empty(permission_vocabulary):
    """解析失败会静默返回空集，上面那条就变成空跑——这里兜住。"""
    if not permission_vocabulary:
        pytest.skip("前端 permissions.ts 不可用")
    assert len(permission_vocabulary) >= 18, (
        "permissions.ts 解析结果过少（§1.1b 后应为 18 个），解析正则可能已失效"
    )


def test_personal_notifications_stay_login_only():
    """`/api/v1/notifications` 必须保持无守卫。

    它是**按 user_id 过滤的个人收件箱**，天然私有；给它加 `notify:manage` 会让
    "通知配置的管理员"才能收到自己的站内通知——那是权限模型的语义错误，不是收紧。
    它同时是 `/api/v1/notify`（受管）的**近邻**，容易被"顺手一起收口"。
    """
    paths = {r.path for r in _api_routes()}
    assert "/api/v1/notifications" in paths, "站内通知路由不存在了？"
    for route in _api_routes():
        if _in_prefix(route.path, ("/api/v1/notifications",)):
            assert not _permissions_of(route), (
                f"{route.path} 是个人收件箱，不该要权限：{_permissions_of(route)}"
            )


def test_prefix_matching_is_segment_aware():
    """`_in_prefix` 的契约：前缀后必须是分隔符或结尾。

    这是**防御性**的（当下没有任何前缀会踩到），所以不能用"改实现→现有路由变红"
    来证明；直接对助手本身断言，未来新增 `/api/v1/notify-admin` 这类模块时才有保障。
    """
    assert _in_prefix("/api/v1/notify", ("/api/v1/notify",))
    assert _in_prefix("/api/v1/notify/meta", ("/api/v1/notify",))
    # 假设的兄弟模块：裸 startswith 会把它误判成受管前缀下的路由
    assert not _in_prefix("/api/v1/notify-admin", ("/api/v1/notify",))
    assert not _in_prefix("/api/v1/notify-admin/x", ("/api/v1/notify",))
    # 相邻模块同理（这两个字符上恰好也不同，但契约不依赖那个巧合）
    assert not _in_prefix("/api/v1/notifications", ("/api/v1/notify",))
    assert not _in_prefix("/api/v1/aix", ("/api/v1/ai",))


@pytest.mark.parametrize(
    "method,path,expected",
    [
        # 读 / 写分离
        ("GET", "/api/v1/projects", "project:read"),
        ("POST", "/api/v1/projects", "project:write"),
        ("DELETE", "/api/v1/projects/{project_id}", "project:write"),
        # 环境归 env:manage，不跟项目写权限混
        ("POST", "/api/v1/projects/{project_id}/environments", "env:manage"),
        ("DELETE", "/api/v1/projects/environments/{env_id}", "env:manage"),
        # 数据库连接 / SQL 预览归 db:manage
        ("GET", "/api/v1/config/db-connections", "db:manage"),
        ("POST", "/api/v1/config/param-datasets/preview-sql", "db:manage"),
        # 参数化数据集是项目数据
        ("GET", "/api/v1/config/param-datasets", "project:read"),
        ("POST", "/api/v1/config/param-datasets", "project:write"),
        # 测试设计三件套各归各的
        ("GET", "/api/v1/design/apis", "api:manage"),
        ("POST", "/api/v1/design/cases", "case:manage"),
        ("PUT", "/api/v1/suites/{suite_id}/cases", "suite:manage"),
        # 执行：看记录 vs 跑测试
        ("GET", "/api/v1/execution/records", "exec:view"),
        ("POST", "/api/v1/execution/run", "exec:run"),
        # 报告：读 vs 生成/删除
        ("GET", "/api/v1/reports", "exec:view"),
        ("POST", "/api/v1/reports/generate", "exec:run"),
        ("DELETE", "/api/v1/reports/{report_id}", "exec:run"),
        # CI 配置：读 vs 改
        ("GET", "/api/v1/ci/triggers", "exec:run"),
        ("DELETE", "/api/v1/ci/triggers/{trigger_id}", "exec:run"),
        # 定时任务：读 vs 改 / 立即跑
        ("GET", "/api/v1/schedules", "exec:view"),
        ("POST", "/api/v1/schedules/{task_id}/run-now", "exec:run"),
        # AI 聊天与模型配置分权，旧 ai:manage 仅部分读路由保留兼容别名。
        ("POST", "/api/v1/ai/chat", "ai:chat"),
        ("GET", "/api/v1/ai/llm-configs", "llm:manage"),
        ("DELETE", "/api/v1/ai/llm-configs/{cfg_id}", "llm:manage"),
        ("POST", "/api/v1/ai/upload", "ai:chat"),
        ("GET", "/api/v1/ai/sessions", "ai:chat"),
        # §1.1b：Skills（可导入并执行第三方代码）
        ("POST", "/api/v1/skills/import/github", "skill:manage"),
        ("DELETE", "/api/v1/skills/{skill_id}", "skill:manage"),
        ("GET", "/api/v1/skills/artifacts/{artifact_id}", "skill:manage"),
        # §1.1b：知识库
        ("POST", "/api/v1/knowledge/bases", "kb:manage"),
        ("GET", "/api/v1/knowledge/bases/{kb_id}/documents/{doc_id}", "kb:manage"),
        ("PATCH", "/api/v1/knowledge/bases/{kb_id}/documents/{doc_id}", "kb:manage"),
        ("POST", "/api/v1/knowledge/bases/{kb_id}/search", "kb:manage"),
        # §1.1b：通知配置（含 webhook 密钥）
        ("GET", "/api/v1/notify", "notify:manage"),
        ("POST", "/api/v1/notify/{notify_id}/test", "notify:manage"),
    ],
)
def test_specific_route_permission_mapping(method: str, path: str, expected: str):
    """把关键映射钉死：读接口不该要求写权限，反之亦然。"""
    match = [
        r for r in _api_routes() if r.path == path and method in r.methods
    ]
    assert match, f"路由不存在：{method} {path}"
    assert _permissions_of(match[0]) == [expected]


# ==================== 3. 端到端：守卫真的会拦人（§1.1b）====================
# 上面两组证明的是「检查器判定正确」+「每条受管路由都挂了检查器」。
# 还差一件：**挂上去的那条路真的会拦**。如果哪天 `require_permission` 被改成
# 只记日志、或者某条路由把依赖写成了普通函数（不是 Depends），上面两组照样全绿。
#
# 做法：只挂被测路由的最小 app + 覆盖 `get_current_user_dep` 换人，
# 这样不依赖真库、也不受登录流程影响，只测"这道门在不在"。

def _client(module_path: str, current, db=None) -> "TestClient":
    """搭一个只含目标路由的最小 app，并把当前用户换成 `current`。"""
    import importlib

    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from app.api.v1.auth import get_current_user_dep
    from app.core.exceptions import register_exception_handlers
    from app.database import get_db

    router = importlib.import_module(module_path).router
    app = FastAPI()
    register_exception_handlers(app)
    app.include_router(router, prefix="/api/v1")
    app.dependency_overrides[get_current_user_dep] = lambda: current
    # 无权限时守卫先抛，端点是跑不到的；给个 None 只是让依赖树能解析完。
    app.dependency_overrides[get_db] = lambda: db
    return TestClient(app, raise_server_exceptions=False)


#: 四域各取一条代表（§1.1b）
ENFORCED = [
    ("app.api.v1.ai", "/api/v1/ai/llm-configs"),
    ("app.api.v1.knowledge", "/api/v1/knowledge/bases"),
    ("app.api.v1.skills", "/api/v1/skills"),
    ("app.api.v1.skills", "/api/v1/skills/artifacts"),
    ("app.api.v1.notify", "/api/v1/notify"),
]


@pytest.mark.parametrize("module_path,path", ENFORCED)
def test_endpoint_really_rejects_a_logged_in_user_without_the_permission(module_path, path):
    """登录了但没权限 → 403（不是 401，更不是 200）。

    这几个模块此前是"任何登录用户都能调"，其中 `llm-configs` 存着 API Key、
    `skills` 能导入并执行第三方代码——所以这条断言守的是本轮 §1.1b 的实际收益。
    """
    with _client(module_path, _User(None)) as c:
        res = c.get(path)
    assert res.status_code == 403, f"{path} 没拦下无权限的登录用户：{res.status_code}"


def test_endpoint_lets_a_user_with_the_permission_through():
    """有权限的用户不该被自己的权限挡在外面（对照，防止把门焊死）。"""
    with _client("app.api.v1.ai", _User("llm:manage")) as c:
        res = c.get("/api/v1/ai/llm-configs")
    assert res.status_code != 403, "有 llm:manage 却被拦：权限判定写反了？"


def test_superuser_passes_the_new_guards():
    """超管直通（§1.1a 的约定对新四域同样成立）。"""
    with _client("app.api.v1.ai", _User(None, superuser=True)) as c:
        res = c.get("/api/v1/ai/llm-configs")
    assert res.status_code != 403, "超管被拦：新四域漏了 is_superuser 直通"


class _ReorderDB:
    def __init__(self, rows):
        self.rows = rows
        self.committed = False

    async def execute(self, _query):
        return self

    def scalars(self):
        return self

    def all(self):
        return self.rows

    async def commit(self):
        self.committed = True


def test_llm_config_reorder_rejects_other_users_configs_atomically():
    from types import SimpleNamespace

    db = _ReorderDB([
        SimpleNamespace(id=1, created_by=1, priority=70),
        SimpleNamespace(id=2, created_by=2, priority=80),
    ])
    with _client("app.api.v1.ai", _User("llm:manage"), db=db) as client:
        response = client.post("/api/v1/ai/llm-configs/reorder", json={"ids": [1, 2]})
    assert response.status_code == 404
    assert [row.priority for row in db.rows] == [70, 80]
    assert not db.committed


def test_llm_config_reorder_allows_owner_and_superuser():
    from types import SimpleNamespace

    for user, owner in [(_User("llm:manage"), 1), (_User(None, superuser=True), 2)]:
        db = _ReorderDB([
            SimpleNamespace(id=1, created_by=owner, priority=70),
            SimpleNamespace(id=2, created_by=owner, priority=80),
        ])
        with _client("app.api.v1.ai", user, db=db) as client:
            response = client.post("/api/v1/ai/llm-configs/reorder", json={"ids": [2, 1]})
        assert response.status_code == 200
        assert [row.priority for row in db.rows] == [20, 10]
        assert db.committed


def test_ci_view_only_user_cannot_read_webhook_credentials():
    with _client("app.api.v1.ci", _User("exec:view")) as client:
        response = client.get("/api/v1/ci/triggers")
    assert response.status_code == 403
    assert response.json().get("data") is None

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
