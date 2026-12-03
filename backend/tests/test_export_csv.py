"""CSV 导出（§1.12h）。

`GET /audit-logs/export` 与 `GET /ai/usage/export` —— "导出给合规看"是本仓
连续三轮（§25.5 / §27.5 / §28.5）都点着的那件事，在此之前只能一页页看。

这一组钉住九件事：

1. **响应形态**：`text/csv`、UTF-8 **BOM**（不带的话 Excel 打开中文全是乱码）、
   `Content-Disposition` 里的文件名是**纯 ASCII**（前端那个 `filename="?([^";]+)"?`
   的正则认不出 RFC 5987 的 `filename*=UTF-8''`，中文名会变成百分号编码）。
2. **不分页**：造 `> page_size` 行，导出要拿到**全部**匹配行 —— 合规要的不是当前页。
3. **与列表同源**：同一筛选下导出的行数 == 列表的 `total`。
   两个端点各写一份过滤的症状正是"导出与列表不一致"，而两边都不报错。
4. **NULL → 空单元格**，不是 `0` 也不是 `"None"`（§1.12f 那条纪律在 CSV 里同样成立：
   写成 0 会让"计量有洞"与"真的用了 0 个"变成同一个数）。
5. **超上限 400 且报出"匹配 N 条 / 上限 M 条"**：**绝不静默截断**
   （`_clean_gate_records.py` 打印"复查：还剩 0 条"就是那个教训）。
6. **CSV 公式注入防护**：以 `= + - @` 开头的单元格加前导 `'`。
7. **权限**：两个端点都与各自的列表端点同权限（`audit:view` / `ai:manage`）。
8. **导出留痕**：四个导出端点都 `mark_audit` 强制审计（GET 默认不记）——
   "谁把哪张表拉走了多少行"必须查得到。
9. **JSON 导出**（`?format=json`）：与 CSV 同一批行、同上限、同留痕；
   键是稳定英文名（与 CSV 表头同序等长，有守卫），`NULL` 是 `null` 不是 `"None"`；
   `format` 域外值 400 并列出合法值。
"""
from __future__ import annotations

import csv
import io
import json

import pytest
import pytest_asyncio
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

import app.models  # noqa: F401
from app.api.v1 import audit as audit_api
from app.api.v1 import execution as execution_api
from app.api.v1 import reports as reports_api
from app.api.v1.ai import usage as usage_api
from app.api.v1.auth import get_current_user_dep
from app.core import csv_export
from app.core.audit import ACTOR_USER, OUTCOME_SUCCESS, AuditMiddleware
from app.core.exceptions import register_exception_handlers
from app.database import Base, get_db
from app.models.ai import ChatMessage, ChatSession
from app.models.audit import AuditLog
# 这个名字以 Test 开头，pytest 会想把它当测试类收集 —— 在导入处改名。
from app.models.execution import ExecutionRecord, TestReport as ReportRow
from app.models.mixins import utcnow
from app.models.system import User

AUDIT_CSV = "/api/v1/audit-logs/export"
AUDIT_LIST = "/api/v1/audit-logs"
USAGE_CSV = "/api/v1/ai/usage/export"
USAGE_LIST = "/api/v1/ai/usage"
RECORDS_CSV = "/api/v1/execution/records/export"
RECORDS_LIST = "/api/v1/execution/records"
REPORTS_CSV = "/api/v1/reports/export"
REPORTS_LIST = "/api/v1/reports"


# ==================== 夹具 ====================
@pytest_asyncio.fixture
async def maker(tmp_path, monkeypatch):
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'export.db'}")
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
    def __init__(self, perms: str | None, *, superuser: bool = False):
        self.id = 1
        self.is_superuser = superuser
        self.roles = [_Role(perms)] if perms is not None else []


def _app(db, perms: str | None) -> FastAPI:
    app = FastAPI()
    register_exception_handlers(app)
    app.include_router(audit_api.router, prefix="/api/v1")
    app.include_router(usage_api.router, prefix="/api/v1/ai")
    app.include_router(execution_api.router, prefix="/api/v1")
    app.include_router(reports_api.router, prefix="/api/v1")

    async def _override_db():
        yield db

    async def _override_user():
        return _User(perms)

    app.dependency_overrides[get_db] = _override_db
    app.dependency_overrides[get_current_user_dep] = _override_user
    return app


async def _get(app: FastAPI, url: str, **params):
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        return await client.get(url, params=params)


async def _seed_records(db, rows: list[dict]) -> None:
    for i, r in enumerate(rows):
        fields = {"project_id": 1, "name": f"记录{i}", "target_type": "case",
                  "target_id": 1, "status": "passed", "triggered_by": "manual"}
        fields.update(r)
        db.add(ExecutionRecord(**fields))
    await db.commit()


async def _seed_reports(db, rows: list[dict]) -> None:
    for r in rows:
        fields = {"record_id": 1, "report_type": "allure"}
        fields.update(r)
        db.add(ReportRow(**fields))
    await db.commit()


def _rows(res) -> list[list[str]]:
    """把响应体解析成 CSV 行（**先剥 BOM**，否则第一个表头会带 `\\ufeff`）。"""
    text = res.content.decode("utf-8")
    assert text.startswith("\ufeff"), "缺 UTF-8 BOM —— Excel 打开中文会是乱码"
    return list(csv.reader(io.StringIO(text.lstrip("\ufeff"), newline="")))


async def _seed_audits(db, count: int, **over) -> None:
    for i in range(count):
        db.add(
            AuditLog(
                created_at=utcnow(),
                actor_type=over.get("actor_type", ACTOR_USER),
                actor_id=1,
                actor_name=over.get("actor_name", "张三"),
                action=over.get("action", f"act.{i}"),
                method=over.get("method", "POST"),
                path=over.get("path", "/api/v1/x"),
                status_code=200,
                outcome=over.get("outcome", OUTCOME_SUCCESS),
            )
        )
    await db.commit()


async def _seed_usage(db, rows: list[dict]) -> None:
    user = User(username="t", email="t@e.com", hashed_password="x")
    db.add(user)
    await db.flush()
    s = ChatSession(title="s", user_id=user.id)
    db.add(s)
    await db.flush()
    for r in rows:
        fields = {"role": "assistant", "content": "答"}
        fields.update(r)
        db.add(ChatMessage(session_id=s.id, **fields))
    await db.commit()


async def test_selected_audit_export_only_contains_requested_ids(db):
    await _seed_audits(db, 4)
    app = _app(db, "audit:view")
    listed = (await _get(app, AUDIT_LIST)).json()["items"]
    chosen = [listed[0]["id"], listed[2]["id"]]
    for fmt in ("csv", "json"):
        res = await _get(app, AUDIT_CSV, ids=chosen, format=fmt)
        assert res.status_code == 200, res.text
        exported_ids = ([int(row[0]) for row in _rows(res)[1:]] if fmt == "csv"
                        else [row["id"] for row in res.json()])
        assert exported_ids == chosen


async def test_selected_audit_export_rejects_empty_and_invalid_ids(db):
    await _seed_audits(db, 1)
    app = _app(db, "audit:view")
    for ids in ("", "abc", "0"):
        res = await _get(app, AUDIT_CSV, ids=ids)
        assert res.status_code == 422, res.text
    denied = await _get(_app(db, None), AUDIT_CSV, ids=1)
    assert denied.status_code == 403



# ==================== 1. 响应形态 ====================
async def test_csv_response_shape(db):
    await _seed_audits(db, 2)
    res = await _get(_app(db, "audit:view"), AUDIT_CSV)

    assert res.status_code == 200, res.text
    assert res.headers["content-type"].startswith("text/csv")
    disposition = res.headers["content-disposition"]
    assert disposition.startswith("attachment;")
    # 文件名必须**纯 ASCII**：前端那个正则认不出 RFC 5987 的 filename*=UTF-8''
    filename = disposition.split('filename="', 1)[1].rstrip('"')
    assert filename.isascii() and filename.endswith(".csv"), disposition

    parsed = _rows(res)
    assert parsed[0] == audit_api.AUDIT_CSV_HEADER
    assert len(parsed) == 3  # 表头 + 2 行


# ==================== 2 & 3. 不分页 + 与列表同源 ====================
async def test_export_is_not_paginated_and_matches_the_list(db):
    """造 25 行（> 默认 page_size 20）：导出要拿到 25 行，列表的 `total` 也要是 25。"""
    await _seed_audits(db, 25)
    app = _app(db, "audit:view")

    listed = (await _get(app, AUDIT_LIST, page=1, page_size=20)).json()
    exported = _rows(await _get(app, AUDIT_CSV))

    assert listed["total"] == 25 and len(listed["items"]) == 20, "列表应当分页"
    assert len(exported) - 1 == 25, "导出必须拿到**全部**匹配行，不是当前页"
    assert len(exported) - 1 == listed["total"], "导出与列表必须同源（同一份过滤）"


async def test_export_honours_the_same_filters(db):
    await _seed_audits(db, 3, action="user.create")
    await _seed_audits(db, 2, action="user.delete")
    app = _app(db, "audit:view")

    listed = (await _get(app, AUDIT_LIST, action="user.delete")).json()
    exported = _rows(await _get(app, AUDIT_CSV, action="user.delete"))
    assert listed["total"] == 2
    assert len(exported) - 1 == 2, "筛选没生效 —— 导出与列表不同源"

    # 空串 = 不筛（与列表同一处置）
    assert len(_rows(await _get(app, AUDIT_CSV, action=""))) - 1 == 5


# ==================== 4. NULL 是空单元格 ====================
async def test_null_tokens_are_empty_cells_not_zero(db):
    """**本组最重要的一条**（与 §1.12f 同一条纪律）。

    `total_tokens` 为 NULL 有两种成因（没连上 / 连上了但上游没给）。
    写成 `0` 会让"洞"与"真的用了 0 个"变成同一个数 —— 而导出唯一的用途就是对账。
    变异方式：把 `csv_cell` 的 `None → ""` 改成 `→ "0"` 或 `→ str(value)`。
    """
    await _seed_usage(
        db,
        [
            {"provider": "openai", "model": "m", "total_tokens": None,
             "usage_note": "上游未返回 usage"},
            {"provider": "openai", "model": "m", "total_tokens": 0},
        ],
    )
    res = await _get(_app(db, "ai:manage"), USAGE_CSV)
    parsed = _rows(res)
    assert parsed[0] == usage_api.USAGE_CSV_HEADER

    header = parsed[0]
    idx_total = header.index("合计token")
    idx_note = header.index("计量缺口")
    by_note = {r[idx_note]: r for r in parsed[1:]}

    gap = by_note["上游未返回 usage"]
    assert gap[idx_total] == "", f"有洞的行必须留空，实际 {gap[idx_total]!r}"
    # 真的是 0 的那一行必须是 "0"（两者在文件里看得出区别）
    assert by_note[""][idx_total] == "0"


# ==================== 5. 超上限响亮报错 ====================
async def test_over_the_cap_is_400_and_says_how_many(db, monkeypatch):
    monkeypatch.setattr(csv_export, "EXPORT_MAX_ROWS", 3)
    await _seed_audits(db, 4)
    res = await _get(_app(db, "audit:view"), AUDIT_CSV)

    assert res.status_code == 400, "超上限必须响亮报错，不能静默截断"
    assert "4" in res.text and "3" in res.text, res.text


# ==================== 6. 公式注入 ====================
@pytest.mark.parametrize("raw,expect", [
    ("=cmd|'/c calc'!A1", "'=cmd|'/c calc'!A1"),
    ("+1+1", "'+1+1"),
    ("-1", "'-1"),
    ("@SUM(A1)", "'@SUM(A1)"),
    ("正常动作", "正常动作"),
])
def test_formula_injection_is_neutralised(raw, expect):
    assert csv_export.csv_cell(raw) == expect


async def test_formula_looking_action_is_quoted_in_the_file(db):
    """审计的 `action` 来自用户输入 —— 导出文件会被 Excel 打开，不加这一层就是个攻击面。"""
    await _seed_audits(db, 1, action="=HYPERLINK(\"http://evil\")")
    parsed = _rows(await _get(_app(db, "audit:view"), AUDIT_CSV))
    idx = parsed[0].index("动作")
    assert parsed[1][idx].startswith("'=")


# ==================== 7. 单元：csv_cell ====================
def test_csv_cell_basics():
    assert csv_export.csv_cell(None) == ""
    assert csv_export.csv_cell(0) == "0"
    assert csv_export.csv_cell(False) == "false"
    assert csv_export.csv_cell(True) == "true"   # 不是 str(True) 的 "True"
    assert csv_export.csv_cell(12) == "12"


# ==================== 8. 权限 ====================
@pytest.mark.parametrize("url,perm", [(AUDIT_CSV, "audit:view"), (USAGE_CSV, "ai:manage")])
async def test_export_needs_the_same_permission_as_the_list(db, url, perm):
    await _seed_audits(db, 1)
    await _seed_usage(db, [{}])
    assert (await _get(_app(db, perm), url)).status_code == 200
    assert (await _get(_app(db, "some:other"), url)).status_code == 403


async def test_export_route_is_registered_with_the_permission(db):
    """判据落在**路由依赖树**上（与 §1.12f 同一手法）：受管前缀下不许裸奔。"""
    import app.main as main_module

    found: dict[str, list[str]] = {}
    for r in _effective_routes(main_module.app):
        if getattr(r, "path", "") not in (AUDIT_CSV, USAGE_CSV):
            continue
        perms: list[str] = []
        stack = list(r.dependant.dependencies)
        while stack:
            dep = stack.pop()
            p = getattr(dep.call, "required_permission", None)
            if p:
                perms.append(p)
            stack.extend(dep.dependencies)
        found[r.path] = perms

    assert set(found) == {AUDIT_CSV, USAGE_CSV}, f"导出路由没注册上：{sorted(found)}"
    assert found[AUDIT_CSV] == ["audit:view"]
    assert found[USAGE_CSV] == ["ai:usage"]


# ==================== 9. 执行记录 / 报告的导出（§1.12h 收尾）====================
async def test_records_export_shape_and_same_source(db):
    """与列表同源、不分页 —— 与审计 / 用量同构。"""
    await _seed_records(db, [{"status": "failed"} for _ in range(25)])
    await _seed_records(db, [{"status": "passed"}])
    app = _app(db, "exec:view")

    listed = (await _get(app, RECORDS_LIST, status="failed", page=1, page_size=20)).json()
    exported = _rows(await _get(app, RECORDS_CSV, status="failed"))

    assert listed["total"] == 25 and len(listed["items"]) == 20, "列表应当分页"
    assert len(exported) - 1 == 25, "导出必须拿到全部匹配行"
    assert len(exported) - 1 == listed["total"], "导出与列表必须同源"
    assert exported[0] == execution_api.RECORDS_CSV_HEADER


async def test_reports_export_shape_and_same_source(db):
    await _seed_reports(db, [{"report_type": "allure"} for _ in range(3)])
    await _seed_reports(db, [{"report_type": "json"}])
    app = _app(db, "exec:view")

    listed = (await _get(app, REPORTS_LIST, report_type="allure")).json()
    exported = _rows(await _get(app, REPORTS_CSV, report_type="allure"))
    assert listed["total"] == 3 and len(exported) - 1 == 3
    assert exported[0] == reports_api.REPORTS_CSV_HEADER
    # `summary` 缺键 → 空单元格（不是 0）：与 §1.12f 同一条纪律
    idx_rate = exported[0].index("通过率")
    assert exported[1][idx_rate] == ""


@pytest.mark.parametrize("url", [RECORDS_CSV, REPORTS_CSV])
async def test_new_exports_need_the_same_permission_as_the_list(db, url):
    await _seed_records(db, [{}])
    await _seed_reports(db, [{}])
    assert (await _get(_app(db, "exec:view"), url)).status_code == 200
    assert (await _get(_app(db, "some:other"), url)).status_code == 403


# ==================== 10. 路由顺序守卫（本轮踩到的那类坑）====================
def test_static_routes_are_declared_before_the_dynamic_ones_that_would_eat_them():
    """**静态路径必须排在会吃掉它的动态路径之前。**

    FastAPI 按声明顺序匹配：`/records/{record_id}` 一旦排在 `/records/export` 前面，
    后者就被动态段吃掉（`export` 转不成 int → 422），而报错是"参数不合法"，
    **看不出是顺序问题**。这条守卫把整类坑钉死，而不是只钉 `/export` 一个。

    判据（**必须带方法维度**）：对每条动态路由，若存在一条静态路由与它"逐段等长、
    只有动态段位置不同"，**且两者方法有交集**，那么静态那条的下标必须更小。

    > **为什么必须看方法**：Starlette 对"路径匹配但方法不符"只记一个部分匹配、
    > **继续往下找**，所以一条 GET-only 的动态段**不会**吃掉后面的 POST-only 静态段。
    > 第一版守卫漏了这个判据，于是把 7 处"方法互斥"的正常路由误报成遮挡
    > （`/design/apis/{api_id}` 是 PUT/DELETE、`/design/apis/debug` 是 POST）。
    """
    import app.main as main_module
    from fastapi.routing import APIRoute

    routes = [r for r in _effective_routes(main_module.app) if isinstance(getattr(r, "original_route", r), APIRoute)]

    def segs(p: str) -> list[str]:
        return [x for x in p.split("/") if x]

    offenders: list[str] = []
    for i, dyn in enumerate(routes):
        d = segs(dyn.path)
        if not any(x.startswith("{") for x in d):
            continue
        for j, static in enumerate(routes):
            st = segs(static.path)
            if j <= i or len(st) != len(d):
                continue
            if any(x.startswith("{") for x in st):
                continue
            # 逐段比对：动态段可匹配任意字面段，其余必须字面相同
            if not all(ds.startswith("{") or ds == ss for ds, ss in zip(d, st)):
                continue
            # **方法必须有交集**：无交集时 Starlette 会继续往后找，不构成遮挡
            if set(dyn.methods or ()) & set(static.methods or ()):
                offenders.append(
                    f"{static.path} {sorted(static.methods)}（静态）"
                    f"排在 {dyn.path} {sorted(dyn.methods)}（动态）之后"
                )

    assert not offenders, "静态路由被动态路由吃掉：\n" + "\n".join(offenders)


# ==================== 8. 导出留痕 ====================
class _Recorder:
    """假 writer：把中间件要落库的 entry 收进列表（同 test_audit.py 的夹具）。"""

    def __init__(self) -> None:
        self.entries: list[dict] = []

    async def __call__(self, entry: dict) -> bool:
        self.entries.append(entry)
        return True


@pytest.mark.parametrize(
    ("url", "action", "target_type"),
    [
        (AUDIT_CSV, "audit.export", "audit_log"),
        (USAGE_CSV, "ai_usage.export", "chat_usage"),
        (RECORDS_CSV, "execution.export", "execution_record"),
        (REPORTS_CSV, "report.export", "test_report"),
    ],
)
async def test_export_is_audited(db, url, action, target_type):
    """导出是敏感的读：GET 默认不审计，四个导出端点都显式 `mark_audit` 强制留痕。

    writer 换成 recorder（不真落库）；判据是**中间件拿到了这条 entry**，
    不是"源码里出现过 mark_audit 这行字"。
    """
    app = _app(db, "audit:view,ai:manage,exec:view")
    recorder = _Recorder()
    app.add_middleware(AuditMiddleware, writer=recorder)

    res = await _get(app, url)
    assert res.status_code == 200, res.text

    marks = [e for e in recorder.entries if e["action"] == action]
    assert len(marks) == 1, recorder.entries
    entry = marks[0]
    assert entry["method"] == "GET"
    assert entry["target_type"] == target_type
    assert entry["outcome"] == OUTCOME_SUCCESS
    detail = json.loads(entry["detail"])
    assert detail["rows"] == 0


# ==================== 9. JSON 导出（format=json） ====================
JSON_KEYS = {
    AUDIT_CSV: (audit_api.AUDIT_CSV_HEADER, audit_api.AUDIT_JSON_KEYS),
    USAGE_CSV: (usage_api.USAGE_CSV_HEADER, usage_api.USAGE_JSON_KEYS),
    RECORDS_CSV: (execution_api.RECORDS_CSV_HEADER, execution_api.RECORDS_JSON_KEYS),
    REPORTS_CSV: (reports_api.REPORTS_CSV_HEADER, reports_api.REPORTS_JSON_KEYS),
}


def test_json_keys_match_csv_header_length():
    """JSON 键与 CSV 表头/行同序等长 —— 行生产者是同一份，错位了两边会静默分岔。"""
    for url, (header, keys) in JSON_KEYS.items():
        assert len(keys) == len(header), f"{url}: {len(keys)} 键 vs {len(header)} 列"


@pytest.mark.parametrize(
    ("url", "perms"),
    [
        (AUDIT_CSV, "audit:view"),
        (USAGE_CSV, "ai:manage"),
        (RECORDS_CSV, "exec:view"),
        (REPORTS_CSV, "exec:view"),
    ],
)
async def test_export_json_shape(db, url, perms):
    """format=json：application/json + .json 附件名 + 对象数组，键是稳定英文名。"""
    res = await _get(_app(db, perms), url, format="json")
    assert res.status_code == 200, res.text
    assert res.headers["content-type"].startswith("application/json")
    disposition = res.headers["content-disposition"]
    assert ".json" in disposition, disposition
    assert res.json() == []  # 空结果集是空数组，不是报错


async def test_export_json_keeps_null_and_types(db):
    """JSON 里 `None` 是 `null`、布尔仍是布尔 —— 不过 csv_cell 那道字符串化。"""
    await _seed_usage(
        db,
        [
            {"provider": "openai", "model": "m", "total_tokens": None,
             "usage_note": "上游未返回 usage"},
            {"provider": "openai", "model": "m", "total_tokens": 0},
        ],
    )
    res = await _get(_app(db, "ai:manage"), USAGE_CSV, format="json")
    assert res.status_code == 200, res.text
    body = res.json()
    assert len(body) == 2
    by_id = {row["id"]: row for row in body}
    nulls = [r for r in body if r["usage_note"] == "上游未返回 usage"]
    assert len(nulls) == 1 and nulls[0]["total_tokens"] is None
    zeros = [r for r in body if r["usage_note"] is None]
    assert len(zeros) == 1 and zeros[0]["total_tokens"] == 0
    # 键集合与 USAGE_JSON_KEYS 一致（多一个少一个都是分岔）
    assert set(body[0].keys()) == set(usage_api.USAGE_JSON_KEYS)
    assert set(by_id) == {r["id"] for r in body}


async def test_export_json_and_csv_same_rows(db):
    """两个格式导出的是同一批行：同筛选下 JSON 的 id 集合 == CSV 的 id 列。"""
    await _seed_audits(db, 3)
    app = _app(db, "audit:view")
    csv_res = await _get(app, AUDIT_CSV)
    json_res = await _get(app, AUDIT_CSV, format="json")
    csv_ids = sorted(r[0] for r in _rows(csv_res)[1:])
    json_ids = sorted(str(r["id"]) for r in json_res.json())
    assert csv_ids == json_ids and len(json_ids) == 3


async def test_export_format_out_of_vocabulary_400s(db):
    """format 是取值域字段：域外 400 并列出合法值，不是静默按 CSV 导一份。"""
    res = await _get(_app(db, "audit:view"), AUDIT_CSV, format="xml")
    assert res.status_code == 400
    assert "csv" in res.text and "json" in res.text


async def test_export_json_is_audited_with_format(db):
    """JSON 导出同样留痕，且 detail 里带 format（两种格式在审计里能分开统计）。"""
    app = _app(db, "audit:view")
    recorder = _Recorder()
    app.add_middleware(AuditMiddleware, writer=recorder)

    res = await _get(app, AUDIT_CSV, format="json")
    assert res.status_code == 200, res.text
    marks = [e for e in recorder.entries if e["action"] == "audit.export"]
    assert len(marks) == 1
    assert json.loads(marks[0]["detail"])["format"] == "json"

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
