"""执行记录 / 报告列表的过滤（§1.12g）。

§24.5 记的缺口：分页解决了"看不到全部"，但"找某条特定记录"仍要靠翻页。
本组钉住过滤本身，以及**"过滤不能只加参数不校验"**：

1. 每个过滤维度命中 / 不命中；
2. **拼错的取值域一律 400 并列出合法值** —— `?status=don` 会拼出 `WHERE status='don'`
   **静默返回空列表**，用户以为"这段时间没跑过"；
3. 空串 = 不筛（`core/query.py::blank_to_none`），且归一排在取值域校验**之前**；
4. `name` 子串的 LIKE 通配符要转义（`登录_用例` 不该匹配 `登录X用例`）；
5. 时间范围**含端点**；
6. **过滤 + 分页组合**：`total` 是**过滤后**的总数，不是全表；
7. **跨端守卫**：`EXEC_STATUSES` 每个值都得在 `StatusBadge` 的 `map` / `dot` / `labels`
   三处有落点 —— 漏一处会渲染成英文原值 + 灰色兜底（语言与严重度一起错）。
   方向是 **⊆ 不是 ==**：`StatusBadge` 是**跨域共享**徽章，还管 installed / idle / completed。
8. `REPORT_TYPES` 必须含 `native_html` —— 实测发现：`models/execution.py` 那行的注释
   原先漏了它，照注释抄取值域会把一个**真实存在**的筛选值判成非法。
"""
from __future__ import annotations

import re
from datetime import timedelta
from pathlib import Path

import pytest
import pytest_asyncio
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

import app.models  # noqa: F401  注册全部模型，否则建表时 FK 找不到目标表
from app.api.v1 import execution as execution_api
from app.api.v1 import reports as reports_api
from app.api.v1.auth import get_current_user_dep
from app.core.exceptions import register_exception_handlers
from app.core.exec_vocab import EXEC_STATUSES, REPORT_TYPES
from app.database import Base, get_db
# 这行的类名以 Test 开头，pytest 会想把它当测试类收集（报 PytestCollectionWarning）
# —— 所以**在导入处改名**，别在文件里留一个名字像测试的模型类。
from app.models.execution import ExecutionRecord, TestReport as ReportRow
from app.models.mixins import utcnow

RECORDS = "/api/v1/execution/records"
REPORTS = "/api/v1/reports"
REPO = Path(__file__).resolve().parents[2]
UI_INDEX = REPO / "frontend" / "src" / "components" / "ui" / "index.tsx"
HOOKS_EXEC = REPO / "frontend" / "src" / "lib" / "hooks" / "execution.ts"
HOOKS_REPORTS = REPO / "frontend" / "src" / "lib" / "hooks" / "reports.ts"


# ==================== 夹具 ====================
@pytest_asyncio.fixture
async def maker(tmp_path, monkeypatch):
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'exec.db'}")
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
    def __init__(self, perms: str | None = "exec:view", *, superuser: bool = False):
        self.id = 1
        self.is_superuser = superuser
        self.roles = [_Role(perms)] if perms is not None else []


def _app(db, user=None) -> FastAPI:
    app = FastAPI()
    register_exception_handlers(app)
    app.include_router(execution_api.router, prefix="/api/v1")
    app.include_router(reports_api.router, prefix="/api/v1")

    async def _override_db():
        yield db

    async def _override_user():
        return user or _User()

    app.dependency_overrides[get_db] = _override_db
    app.dependency_overrides[get_current_user_dep] = _override_user
    return app


async def _get(app: FastAPI, url: str, **params):
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        return await client.get(url, params=params)


async def _seed_records(db, rows: list[dict]) -> None:
    """造执行记录。`project_id=1` 不建 projects 行 —— SQLite 的外键约束默认是关的，
    这也是本仓既有测试的造数方式（见 `test_notifications.py`）。"""
    for i, r in enumerate(rows):
        fields = {
            "project_id": 1,
            "name": f"记录{i}",
            "target_type": "case",
            "target_id": 1,
            "status": "passed",
            "triggered_by": "manual",
        }
        fields.update(r)
        db.add(ExecutionRecord(**fields))
    await db.commit()


async def _seed_reports(db, rows: list[dict]) -> None:
    for r in rows:
        fields = {"record_id": 1, "report_type": "allure"}
        fields.update(r)
        db.add(ReportRow(**fields))
    await db.commit()


# ==================== 1. 执行记录的过滤维度 ====================
@pytest.mark.parametrize(
    "params,expect",
    [
        ({"status": "failed"}, 2),
        ({"status": "queued"}, 1),
        ({"target_type": "suite"}, 1),
        ({"triggered_by": "ci"}, 2),
        ({"triggered_by": "schedule"}, 0),
    ],
)
async def test_each_filter_dimension(db, params, expect):
    await _seed_records(
        db,
        [
            {"name": "A", "status": "failed", "triggered_by": "manual"},
            {"name": "B", "status": "failed", "triggered_by": "ci"},
            {"name": "C", "status": "queued", "target_type": "suite", "triggered_by": "ci"},
        ],
    )
    app = _app(db)
    res = await _get(app, RECORDS, **params)
    assert res.status_code == 200, res.text
    assert res.json()["total"] == expect


async def test_filters_combine(db):
    """多个条件是 AND，且 `total` 是**过滤后**的总数。"""
    await _seed_records(
        db,
        [
            {"name": "登录", "status": "failed", "triggered_by": "ci"},
            {"name": "登录", "status": "passed", "triggered_by": "ci"},
            {"name": "下单", "status": "failed", "triggered_by": "ci"},
        ],
    )
    app = _app(db)
    body = (await _get(app, RECORDS, status="failed", triggered_by="ci")).json()
    assert body["total"] == 2
    body = (await _get(app, RECORDS, status="failed", triggered_by="ci", name="登录")).json()
    assert body["total"] == 1


async def test_name_is_a_substring_match_with_like_escaped(db):
    """`_` 在 LIKE 里是通配符 —— 不转义的话 `登录_用例` 会把 `登录X用例` 一起捞出来。"""
    await _seed_records(db, [{"name": "登录_用例"}, {"name": "登录X用例"}])
    app = _app(db)
    body = (await _get(app, RECORDS, name="登录_用例")).json()
    assert body["total"] == 1, "LIKE 通配符没转义"


async def test_time_range_includes_both_ends(db):
    base = utcnow()
    await _seed_records(
        db,
        [
            {"name": "早", "created_at": base - timedelta(hours=2)},
            {"name": "中", "created_at": base},
            {"name": "晚", "created_at": base + timedelta(hours=2)},
        ],
    )
    app = _app(db)
    body = (
        await _get(
            app, RECORDS,
            start=(base - timedelta(hours=1)).isoformat(),
            end=(base + timedelta(hours=1)).isoformat(),
        )
    ).json()
    assert body["total"] == 1 and body["items"][0]["name"] == "中"

    # 端点本身也算命中（含端点）
    body = (
        await _get(
            app, RECORDS,
            start=base.isoformat(),
            end=base.isoformat(),
        )
    ).json()
    assert body["total"] == 1 and body["items"][0]["name"] == "中"


async def test_filters_and_pagination_compose(db):
    """过滤后的 `pages` 按过滤后的总数算 —— 不是全表的页数。"""
    await _seed_records(
        db, [{"status": "failed", "name": f"F{i}"} for i in range(25)]
    )
    await _seed_records(db, [{"status": "passed", "name": f"P{i}"} for i in range(100)])
    app = _app(db)
    body = (await _get(app, RECORDS, status="failed", page=2, page_size=10)).json()
    assert body["total"] == 25
    assert body["pages"] == 3
    assert len(body["items"]) == 10


# ==================== 2. 取值域：拼错要响亮 ====================
@pytest.mark.parametrize(
    "field,value",
    [
        ("status", "don"),          # 少一个 e
        ("status", "done"),         # 这是**压测**的状态，不属执行记录 —— 混用会静默空
        ("target_type", "cases"),
        ("triggered_by", "cron"),
    ],
)
async def test_bad_vocabulary_value_is_400_and_lists_legal_ones(db, field, value):
    await _seed_records(db, [{}])
    app = _app(db)
    res = await _get(app, RECORDS, **{field: value})
    assert res.status_code == 400, f"{field}={value} 应当 400，实际 {res.status_code}"
    # 报文里要能看到合法值，用户才知道是拼错了（而不是"真的没有数据"）
    assert field in res.text
    assert "pending" in res.text or "case" in res.text or "manual" in res.text


async def test_blank_filter_values_mean_no_filter(db):
    """`?status=` 给的是**空串**不是 `None`；不归一会拼出 `WHERE status = ''` 静默空。
    而且归一必须排在取值域校验**之前** —— 否则空串会被当成非法值 400。"""
    await _seed_records(db, [{"status": "passed"}, {"status": "failed"}])
    app = _app(db)
    res = await _get(app, RECORDS, status="", target_type="", triggered_by="", name="")
    assert res.status_code == 200, res.text
    assert res.json()["total"] == 2

    # 只有空白**不算**空串：那是用户真敲进去的字符
    assert (await _get(app, RECORDS, status=" ")).status_code == 400


# ==================== 3. 报告的过滤 ====================
async def test_report_filters(db):
    await _seed_reports(
        db,
        [
            {"report_type": "allure", "record_id": 1},
            {"report_type": "json", "record_id": 1},
            {"report_type": "native_html", "record_id": 2},
            {"report_type": "xhtml", "record_id": 2},
        ],
    )
    app = _app(db)
    assert (await _get(app, REPORTS)).json()["total"] == 4
    assert (await _get(app, REPORTS, report_type="native_html")).json()["total"] == 1
    assert (await _get(app, REPORTS, record_id=1)).json()["total"] == 2
    assert (await _get(app, REPORTS, record_id=2, report_type="xhtml")).json()["total"] == 1
    assert (await _get(app, REPORTS, report_type="")).json()["total"] == 4


async def test_report_html_is_not_a_stored_type(db):
    """`html` 是**请求参数**的取值，不是落库的：它落库前会被翻译成 xhtml / builtin。

    库里永远没有 `html`，所以拿它筛应当**响亮报错**（而不是静默空 ——
    那会让用户以为"没收编过 HTML 报告"，而真相是"这个值不在落库的取值域里"）。
    """
    await _seed_reports(db, [{"report_type": "xhtml"}])
    app = _app(db)
    res = await _get(app, REPORTS, report_type="html")
    assert res.status_code == 400
    assert "native_html" in res.text  # 合法值列表里要有实测补上的那一个


async def test_bad_report_type_is_400(db):
    await _seed_reports(db, [{"report_type": "allure"}])
    app = _app(db)
    res = await _get(app, REPORTS, report_type="allur")
    assert res.status_code == 400


# ==================== 4. 跨端守卫 ====================
def _object_keys(src: str, marker: str, *, after: str | None = None) -> set[str]:
    """取出某个对象字面量的键集。

    `after` 用来把搜索锚在某个函数定义之后 —— 同文件里另一个组件也有个叫 `map`
    的对象，不锚就会取错。键里既有 ASCII 标识符也有中文（`通过:` 是合法的 JS 标识符键）。
    """
    hay = src[src.index(after):] if after else src
    start = hay.index(marker)
    body = hay[start:hay.index("};", start)]
    return set(
        re.findall(r"^\s*([A-Za-z_\u4e00-\u9fff][\w\u4e00-\u9fff]*)\s*:", body, re.M)
    )


def _const_array(path: Path, name: str) -> set[str]:
    """取出 `export const NAME = ["a","b"] as const;` 里的字符串集合。"""
    src = path.read_text(encoding="utf-8")
    start = src.index(f"export const {name} = [")
    body = src[start:src.index("] as const", start)]
    return set(re.findall(r'"([^"]+)"', body))


def test_every_exec_status_has_a_badge_landing():
    """`EXEC_STATUSES` 的每个值都要在 `StatusBadge` 的三处有落点。

    **方向是 ⊆ 不是 ==**：`StatusBadge` 是**跨域共享**的徽章，还管
    installed / idle / completed 等别的域的状态。这里只要求"执行状态一个都不能漏"。

    漏一处的症状是 `labels[status] ?? status` 把英文原值渲染到界面上
    （`error` 就这么露过一次），同时落到灰色兜底色上 —— **语言和严重度一起错**。
    """
    src = UI_INDEX.read_text(encoding="utf-8")
    for marker, name in (
        ("const map: Record<string, string> = {", "map"),
        ("const dot: Record<string, string> = {", "dot"),
        # labels 在 §1.12g 从组件内部提到了**模块级**（`STATUS_LABELS`）——
        # 筛选框也要显示同一套中文，两份表会各自漏键。所以这一处不锚函数。
        ("export const STATUS_LABELS: Record<string, string> = {", "STATUS_LABELS"),
    ):
        keys = _object_keys(
            src, marker,
            after=None if name == "STATUS_LABELS" else "export function StatusBadge",
        )
        assert keys, f"没解析出 {name}（源码结构变了？）"
        missing = sorted(EXEC_STATUSES - keys)
        assert not missing, f"{name} 缺执行状态：{missing}"


def test_frontend_filter_options_match_backend_vocabularies():
    """四个筛选取值域**跨端集合相等**。

    后端对它们做取值域校验（域外 400），所以前端抄错一个值不是"少一个选项"，
    而是"选它就报错"；反过来前端多一个值，用户选了就 400。两侧必须逐字相等。
    """
    from app.core.exec_vocab import (
        EXEC_STATUSES, EXEC_TARGET_TYPES, EXEC_TRIGGERED_BY, REPORT_TYPES,
    )

    assert _const_array(HOOKS_EXEC, "EXEC_STATUS_OPTIONS") == set(EXEC_STATUSES)
    assert _const_array(HOOKS_EXEC, "EXEC_TARGET_TYPE_OPTIONS") == set(EXEC_TARGET_TYPES)
    assert _const_array(HOOKS_EXEC, "EXEC_TRIGGERED_BY_OPTIONS") == set(EXEC_TRIGGERED_BY)
    assert _const_array(HOOKS_REPORTS, "REPORT_TYPE_OPTIONS") == set(REPORT_TYPES)


def test_report_types_include_native_html():
    """实测钉住：`native_html` 是真实落库的取值（`POST /reports/generate` 直存原值）。

    `models/execution.py` 那行的注释原先只写了 json/allure/xhtml/builtin，
    **照它抄取值域会把 native_html 判成非法** —— 这条就是那次实测的固化。
    """
    assert "native_html" in REPORT_TYPES
    assert "html" not in REPORT_TYPES, "html 是请求侧的取值，落库前会被翻译掉"
    assert REPORT_TYPES == {"json", "allure", "xhtml", "builtin", "native_html"}
