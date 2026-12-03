"""接口夹具（§5.39）：conftest 式共享前后置的执行语义与守卫。

平台原有三层前后置没有一层是 conftest：用例级 `pre_*`/`post_*` 每条用例各写一份、
接口资产级 `pre_script` **每次被步骤引用都跑一次**、脚本模板库导入即拷贝。夹具补的
恰好是剩下那三件事，本文件就按这三件事逐条钉：

1. **只跑一次**：会话档夹具在 3 条用例的执行里恰好发 1 次 setup 请求
   （数的是实际发出的请求，不是日志行——日志行是描述，请求才是事实）。
2. **隐式生效**：夹具提取的 token 出现在**后续三条用例真正发出的请求头**里。
   断变量字典不算：字典里有、请求头里没有（渲染断了）是本仓踩过的形态。
3. **自动倒序收尾**：多夹具 teardown 是 LIFO，证据同样是请求顺序。
4. **失败语义**：会话档 setup 失败 → 每条用例 error 且报文点名夹具，
   并且**一个用例请求都没发**（用会记账的假 client 钉死，不是"看着像没发"）。
5. 用例档 × 参数化 N 行 → 跑 N 次（用例档挂在 exec_item，那是三条引擎路唯一公共入口）。
6. `apply_to="suite"` 只在勾中的套件里装载（装载判定在计划期，用真库跑）。
7. 引用守卫：被夹具引用的接口 / 库连接不许删（SQLite 的 ondelete 是死的，只能应用层拦）。
8. 清理 SQL 的 `${var}` 渲染 + 未命中占位符不执行——顺带修的既有缺陷，连 sqlite
   目标库的连接参数一起（`connect_timeout` 硬塞给 sqlite3 会让 connect 当场 TypeError）。
"""
from __future__ import annotations

import pytest
import pytest_asyncio
from sqlalchemy import text
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

import app.models  # noqa: F401  注册全部模型，否则建表时 FK 找不到目标表
from app.core.exceptions import ConflictError
from app.database import Base
from app.models.execution import ExecutionRecord
from app.models.project import DBConnection, Project
from app.models.testdesign import Api, ApiFixture, Suite, TestCase
from app.runner.pytest_driver import ExecItem, ExecSession, run_session
from app.services.exec_engine import expand_param_cases, load_fixtures

# ==================== 造数小工具 ====================
TOKEN_EXTRACTOR = [{"name": "token", "source": "body", "expr": "$.token", "scope": "global"}]


def _api(aid: int, name: str, path: str, method: str = "POST", extractors=None) -> dict:
    """一条接口资产模板，形态与 build_plan 下发的那份一致。"""
    return {
        "id": aid,
        "name": name,
        "method": method,
        "path": path,
        "headers": {},
        "params": {},
        "assertions": [],
        "extractors": extractors or [],
    }


def _fx(fid: int, name: str, **kw) -> dict:
    """一条夹具纯数据，键与 exec_engine.load_fixtures 的产物一致。"""
    base = {
        "id": fid,
        "name": name,
        "scope": "session",
        "order_no": fid,
        "setup_kind": "api",
        "setup_api_id": None,
        "setup_language": "python",
        "setup_script": None,
        "teardown_kind": "none",
        "teardown_api_id": None,
        "teardown_language": "python",
        "teardown_script": None,
        "teardown_db_conn_id": None,
    }
    base.update(kw)
    return base


def _case(cid: int, url: str = "/me", auth: str = "Bearer ${token}") -> dict:
    """一条最小 API 用例：请求头里带 ${token}，好让"夹具变量到底有没有生效"可断言。"""
    return {
        "id": cid,
        "name": f"用例{cid}",
        "case_type": "api",
        "method": "GET",
        "url": url,
        "request": {"headers": {"Authorization": auth}},
        "assertions": [],
    }


@pytest.fixture()
def wire(monkeypatch):
    """打桩 httpx.Client，按顺序记录**真正发出的**请求。

    /login 路径回一个带 token 的响应体，其余回 {"ok": true}。
    """
    import app.runner.api_runner as mod

    calls: list[dict] = []

    class FakeResp:
        def __init__(self, url: str):
            self._url = url
            self.status_code = 200
            self.headers: dict = {}
            self.cookies: dict = {}
            self.text = "{}"

        def json(self):
            return {"token": "T-1"} if "/login" in self._url else {"ok": True}

    class FakeClient:
        def __init__(self, *a, **kw):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def request(self, method, url, **kw):
            calls.append({"method": method, "url": url, **kw})
            return FakeResp(url)

    monkeypatch.setattr(mod.httpx, "Client", FakeClient)
    return calls


@pytest.fixture()
def exploding_wire(monkeypatch):
    """会炸的假 client：任何一次请求都先记账再抛。

    "一个请求都没发"必须由**记账为空**来证明。只断状态是不够的——真发出去了
    但恰好也失败，状态看起来一模一样。
    """
    import app.runner.api_runner as mod

    calls: list[dict] = []

    class Boom:
        def __init__(self, *a, **kw):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def request(self, method, url, **kw):
            calls.append({"method": method, "url": url})
            raise AssertionError(f"本次执行不该发出任何请求，却发了 {method} {url}")

    monkeypatch.setattr(mod.httpx, "Client", Boom)
    return calls


def _paths(calls: list[dict]) -> list[str]:
    """只留路径，去掉 base_url，便于逐序断言。"""
    return [c["url"].replace("http://x", "") for c in calls]


# ==================== 1 & 2. 只跑一次 + 变量隐式生效 ====================
def test_session_fixture_runs_once_and_its_token_reaches_every_case(wire):
    """会话档夹具：3 条用例只登录 1 次，且三条请求都带上了夹具提取的 token。

    这是夹具区别于「接口资产级前置」的唯一硬指标——后者每次被引用都跑一次，
    10 条用例引用登录接口就登录 10 次。
    """
    session = ExecSession(
        cases=[_case(1), _case(2), _case(3)],
        case_map={},
        base_url="http://x",
        apis={1: _api(1, "登录", "/login", extractors=TOKEN_EXTRACTOR)},
        fixtures=[_fx(1, "登录夹具", setup_api_id=1)],
    )

    info = run_session(session)

    assert info["engine"] == "pytest", f"引擎不是 pytest：{info}"
    assert _paths(wire).count("/login") == 1, f"登录不止一次：{_paths(wire)}"
    me = [c for c in wire if c["url"].endswith("/me")]
    assert len(me) == 3, f"三条用例没都发出请求：{_paths(wire)}"
    assert [c["headers"]["Authorization"] for c in me] == ["Bearer T-1"] * 3, (
        "夹具提取的 token 没进后续用例的请求头（变量字典里有、请求头里没有 = 渲染断了）"
    )
    assert session.passed == 3 and session.failed == 0


def test_without_the_fixture_the_same_cases_are_refused(wire):
    """反证：撤掉夹具，同样三条用例因 ${token} 未命中被**拒发**（§5.33）。

    上一条的绿色必须来自夹具，不能是"反正都能过"。
    """
    session = ExecSession(
        cases=[_case(1), _case(2), _case(3)],
        case_map={},
        base_url="http://x",
        apis={1: _api(1, "登录", "/login", extractors=TOKEN_EXTRACTOR)},
        fixtures=[],
    )

    run_session(session)

    assert wire == [], "没有夹具时占位符未命中，请求本该一个都发不出去"
    assert session.failed == 3
    assert all("${token}" in (r.get("error") or _first_error(r)) for r in session.results)


def _first_error(res: dict) -> str:
    for step in res.get("steps") or []:
        err = step.get("error") if isinstance(step, dict) else getattr(step, "error", "")
        if err:
            return str(err)
    return ""


# ==================== 3. teardown 倒序 ====================
def test_multiple_fixtures_tear_down_in_lifo_order(wire):
    """setup 按 order_no 正序、teardown 倒序（conftest 语义）。证据是请求顺序本身。"""
    session = ExecSession(
        cases=[_case(1, auth="none")],
        case_map={},
        base_url="http://x",
        apis={
            11: _api(11, "建租户", "/setup-a"),
            12: _api(12, "建用户", "/setup-b"),
            21: _api(21, "删租户", "/teardown-a"),
            22: _api(22, "删用户", "/teardown-b"),
        },
        fixtures=[
            _fx(1, "租户夹具", order_no=1, setup_api_id=11, teardown_kind="api", teardown_api_id=21),
            _fx(2, "用户夹具", order_no=2, setup_api_id=12, teardown_kind="api", teardown_api_id=22),
        ],
    )

    run_session(session)

    assert _paths(wire) == ["/setup-a", "/setup-b", "/me", "/teardown-b", "/teardown-a"], (
        f"setup 不是正序或 teardown 不是倒序：{_paths(wire)}"
    )


def test_teardown_runs_even_when_the_case_fails(wire):
    """用例挂了收尾照跑：不跑的话夹具建的数据留在被测库里，下次撞唯一键才发现。"""
    session = ExecSession(
        cases=[
            {
                **_case(1, auth="none"),
                # 断言必挂：假 client 一律回 200
                "assertions": [{"type": "status_code", "expected": 500}],
            }
        ],
        case_map={},
        base_url="http://x",
        apis={11: _api(11, "建数据", "/setup-a"), 21: _api(21, "删数据", "/teardown-a")},
        fixtures=[_fx(1, "数据夹具", setup_api_id=11, teardown_kind="api", teardown_api_id=21)],
    )

    run_session(session)

    assert session.failed == 1, "断言本该失败，用例状态不对说明这条测试没测到点上"
    assert "/teardown-a" in _paths(wire), f"用例失败后收尾没跑：{_paths(wire)}"


# ==================== 4. 会话档 setup 失败 ====================
def test_session_setup_failure_aborts_the_run_without_sending_anything(exploding_wire):
    """会话档 setup 挂了：每条用例 error 且报文点名夹具，且一个用例请求都没发。

    夹具准备的正是用例的前提（登录态、基础数据）。硬跑只会产出一批"401 未授权"式的
    断言失败，真因被埋在 N 条无关报文底下。
    """
    session = ExecSession(
        cases=[_case(1), _case(2), _case(3)],
        case_map={},
        base_url="http://x",
        fixtures=[
            _fx(
                1,
                "炸掉的夹具",
                setup_kind="script",
                setup_script="raise RuntimeError('准备数据失败')",
            )
        ],
    )

    info = run_session(session)

    assert exploding_wire == [], f"本该零请求，实际发了：{exploding_wire}"
    assert info["engine"] == "fixture-aborted", f"engine 没如实报卡在夹具上：{info}"
    assert session.failed == 3 and session.passed == 0
    assert len(session.results) == 3, "中止时缺了执行项的占位结果，执行记录会少条数"
    for res in session.results:
        assert res["status"] == "error"
        assert "炸掉的夹具" in res["error"], f"报文里没有夹具名：{res['error']}"
        assert "准备数据失败" in res["error"], f"报文里没有根因：{res['error']}"


def test_a_later_fixture_is_not_entered_after_an_earlier_one_fails(wire):
    """setup 链断了后面的夹具不再请求（pytest 语义），也不会给它跑 teardown。"""
    session = ExecSession(
        cases=[_case(1, auth="none")],
        case_map={},
        base_url="http://x",
        apis={12: _api(12, "第二个", "/setup-b"), 22: _api(22, "第二个的收尾", "/teardown-b")},
        fixtures=[
            _fx(1, "先挂的", order_no=1, setup_kind="script", setup_script="raise RuntimeError('x')"),
            _fx(2, "后面的", order_no=2, setup_api_id=12, teardown_kind="api", teardown_api_id=22),
        ],
    )

    run_session(session)

    assert wire == [], f"前一个夹具挂了，后面的却还是跑了：{_paths(wire)}"


# ==================== 5. 用例档 × 参数化 ====================
def test_case_scope_fixture_runs_once_per_parameterized_row(wire):
    """用例档夹具按**执行项**跑：一条用例参数化成 3 行就跑 3 次。

    挂载点是 exec_item（三条引擎路唯一公共入口），所以这条同时钉住"参数化后
    每行都过夹具"这件事。
    """
    expanded, _ = expand_param_cases(
        [_case(1, url="/u/${uid}", auth="none")],
        {"users": [{"uid": "1"}, {"uid": "2"}, {"uid": "3"}]},
    )
    assert len(expanded) == 3, "前提没成立：参数化没展开成 3 项"

    session = ExecSession(
        cases=[_case(1, url="/u/${uid}", auth="none")],
        items=[ExecItem(case=c) for c in expanded],
        case_map={},
        base_url="http://x",
        apis={31: _api(31, "准备", "/prep")},
        fixtures=[_fx(1, "每例准备", scope="case", setup_api_id=31)],
    )

    run_session(session)

    assert _paths(wire).count("/prep") == 3, f"用例档夹具没按行跑：{_paths(wire)}"
    assert _paths(wire) == ["/prep", "/u/1", "/prep", "/u/2", "/prep", "/u/3"]


def test_case_scope_fixture_records_land_on_the_result(wire):
    """用例档夹具的执行记录挂在 `res["fixtures"]` 上——报告与日志靠它渲染。"""
    session = ExecSession(
        cases=[_case(1, auth="none")],
        case_map={},
        base_url="http://x",
        apis={31: _api(31, "准备", "/prep")},
        fixtures=[_fx(1, "每例准备", scope="case", setup_api_id=31)],
    )

    run_session(session)

    records = session.results[0].get("fixtures")
    assert records, "结果里没有夹具记录，报告/日志两处就都渲染不出来"
    assert records[0]["name"] == "每例准备"
    assert records[0]["phase"] == "setup" and records[0]["status"] == "ok"


def test_case_scope_failure_only_aborts_that_item(wire):
    """用例档 setup 失败只让该项 error，其余照跑——对齐接口级前置的语义。

    夹具是全项目共享的，所以这里用"第 2 项自己挂"造不出来；改用一个只对
    某一项成立的断言前提：夹具的 setup 接口在 apis 里缺失（计划期折叠断了）。
    """
    session = ExecSession(
        cases=[_case(1, auth="none"), _case(2, auth="none")],
        case_map={},
        base_url="http://x",
        apis={},  # 刻意不给夹具的接口模板
        fixtures=[_fx(1, "缺模板的夹具", scope="case", setup_api_id=99)],
    )

    run_session(session)

    assert wire == [], "夹具没就绪就不该发用例请求"
    assert session.failed == 2
    for res in session.results:
        assert "缺模板的夹具" in res["error"]
        assert "未随执行计划下发" in res["error"], f"没说清是计划期没装载：{res['error']}"


# ==================== 6 & 7. 计划期装载与引用守卫（真库） ====================
@pytest_asyncio.fixture
async def db(tmp_path):
    """文件库而非 :memory:：后者在 aiosqlite 下走 StaticPool，事务隔离是假的。"""
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'fixture.db'}")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    async with async_sessionmaker(engine, expire_on_commit=False)() as session:
        yield session
    await engine.dispose()


async def _seed(db) -> dict:
    proj = Project(name="夹具项目")
    db.add(proj)
    await db.flush()
    api = Api(project_id=proj.id, name="登录", path="/login")
    conn = DBConnection(
        project_id=proj.id,
        name="被测库",
        dialect="sqlite",
        host="127.0.0.1",
        port=0,
        username="u",
        password="p",
        database="t.db",
    )
    suite_a = Suite(project_id=proj.id, name="甲套件")
    suite_b = Suite(project_id=proj.id, name="乙套件")
    db.add_all([api, conn, suite_a, suite_b])
    await db.flush()
    return {
        "project": proj.id,
        "api": api.id,
        "conn": conn.id,
        "suite_a": suite_a.id,
        "suite_b": suite_b.id,
    }


async def test_suite_scoped_fixture_only_loads_for_that_suite(db):
    """`apply_to="suite"` 只在它勾中的套件执行里装载，别的套件与散跑一律不装。"""
    ids = await _seed(db)
    db.add_all(
        [
            ApiFixture(
                project_id=ids["project"], name="全项目夹具", setup_api_id=ids["api"], order_no=1
            ),
            ApiFixture(
                project_id=ids["project"],
                name="甲套件夹具",
                setup_api_id=ids["api"],
                apply_to="suite",
                suite_ids=f"[{ids['suite_a']}]",
                order_no=2,
            ),
            ApiFixture(
                project_id=ids["project"],
                name="停用的夹具",
                setup_api_id=ids["api"],
                enabled=0,
                order_no=3,
            ),
        ]
    )
    await db.commit()

    in_a, notes_a = await load_fixtures(db, ids["project"], ids["suite_a"])
    in_b, _ = await load_fixtures(db, ids["project"], ids["suite_b"])
    loose, _ = await load_fixtures(db, ids["project"], None)

    assert [f["name"] for f in in_a] == ["全项目夹具", "甲套件夹具"]
    assert [f["name"] for f in in_b] == ["全项目夹具"], "套件级夹具漏到别的套件里了"
    assert [f["name"] for f in loose] == ["全项目夹具"], "散跑没有当前套件，套件级夹具不该装载"
    assert notes_a and "装载 2 个接口夹具" in notes_a[0], (
        f"装载提示缺失——「没装载」和「装载了但没生效」在现场是同一个症状：{notes_a}"
    )


async def test_api_referenced_by_a_fixture_cannot_be_deleted(db):
    """被夹具引用的接口不许删。SQLite 的 ondelete 是死的，只能应用层拦。"""
    from app.api.v1.testdesign import delete_api

    ids = await _seed(db)
    db.add(
        ApiFixture(project_id=ids["project"], name="登录夹具", setup_api_id=ids["api"])
    )
    await db.commit()

    with pytest.raises(ConflictError) as exc:
        await delete_api(ids["api"], _=None, db=db)
    assert "登录夹具" in str(exc.value), "拒绝了但没说是谁在引用，用户不知道去哪儿改"


async def test_db_connection_referenced_by_a_fixture_cannot_be_deleted(db):
    """被夹具清理 SQL 引用的库连接不许删：删了只会在下次 teardown 里静默跳过。"""
    from app.api.v1.config import delete_db_connection

    ids = await _seed(db)
    db.add(
        ApiFixture(
            project_id=ids["project"],
            name="下单夹具",
            setup_api_id=ids["api"],
            teardown_kind="sql",
            teardown_script="DELETE FROM orders",
            teardown_db_conn_id=ids["conn"],
        )
    )
    await db.commit()

    with pytest.raises(ConflictError) as exc:
        await delete_db_connection(ids["conn"], _=None, db=db)
    assert "下单夹具" in str(exc.value)


async def test_unreferenced_api_still_deletes(db):
    """守卫不能把"没人引用"也拦下来——那就成了接口删不掉。"""
    from app.api.v1.testdesign import delete_api

    ids = await _seed(db)
    out = await delete_api(ids["api"], _=None, db=db)
    assert out["code"] == 200


# ==================== 装载提示要活过"关掉弹窗再点开" ====================
@pytest_asyncio.fixture
async def notes_db(tmp_path, monkeypatch):
    """能安全跑 finalize 的库。

    比上面的 `db` 多两件事，都是被迫的：
    1. **把全局 session 工厂指到测试库**。finalize 末尾要推站内通知，而
       `push_notification` 刻意不接调用方的 session，自己
       `from app.database import async_session_maker`（为的是通知写挂不回滚执行状态）。
       不改指向的话，跑一次单测就往真实的 atp_dev.db 里塞通知行——本机铃铛里凭空
       多出几条指向不存在记录的假消息。
    2. **WAL + busy_timeout**：finalize 先 commit 再通知，通知那条连接是另开的；
       没有这两个 pragma，写锁一撞就是干等到超时再静默失败（第二十四轮踩过）。
    """
    from sqlalchemy import event

    url = f"sqlite+aiosqlite:///{(tmp_path / 'notes.db').as_posix()}"
    engine = create_async_engine(url)

    @event.listens_for(engine.sync_engine, "connect")
    def _pragmas(dbapi_conn, _record):
        cursor = dbapi_conn.cursor()
        try:
            cursor.execute("PRAGMA journal_mode=WAL")
            cursor.execute("PRAGMA busy_timeout=15000")
        finally:
            cursor.close()

    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    maker = async_sessionmaker(engine, expire_on_commit=False)
    monkeypatch.setattr("app.database.async_session_maker", maker)
    async with maker() as session:
        yield session
    await engine.dispose()


async def test_load_note_survives_reopening_the_record(notes_db, tmp_path, monkeypatch):
    """装载提示必须**落库**，事后点开那条执行记录还能看到。

    这条提示的全部用处是把"夹具没装载"和"装载了但没生效"分成两种可区分的症状。
    可它原先只存在于 `/execution/run` 的即时响应里，而人看一次失败执行最常见的姿态
    恰恰是**事后**从记录列表（或铃铛深链）点开——一进来提示就没了，于是最需要它的
    时候它不在。所以这里走的是"读记录"那条路（`get_record_detail`），不是复读
    `run_execution` 的返回值：后者本来就带 notes，拿它断言证明不了任何事。

    `expunge_all()` 同理不是摆设：不清 identity map 的话 `db.get` 直接命中内存里那个
    对象，**列压根没落盘也照样绿**。清掉之后 get_record_detail 必须真发一条 SELECT。

    `chdir(tmp_path)`：finalize 顺手写 HTML 兜底报告，路径是相对的，而 pytest 的
    cwd 就是 backend/——不改目录会在真报告目录里留下无主的 record-N。
    """
    monkeypatch.chdir(tmp_path)
    from app.api.v1.execution import get_record_detail
    from app.services.exec_engine import ExecPlan, create_record, finalize

    ids = await _seed(notes_db)
    plan = ExecPlan(
        project_id=ids["project"], cases=[], case_map={}, target_type="case", target_id=1
    )
    plan.notes.append("本次执行装载 1 个接口夹具：会话级 1、用例级 0（登录夹具）")
    plan.notes.append("参数化展开 3 条")
    out = {
        "passed": 1, "failed": 0, "skipped": 0, "duration_ms": 1,
        "results": [], "engine": "pytest",
    }

    record = await create_record(notes_db, plan, name="装载提示落库", triggered_by="manual")
    await finalize(notes_db, record, plan, out, publish_sse=False, user_id=None)

    rid = record.id
    notes_db.expunge_all()
    detail = await get_record_detail(rid, _=None, db=notes_db)
    notes = detail["data"]["notes"]
    assert notes == plan.notes, f"点开记录时提示没了或变形：{notes}"


async def test_record_without_notes_reads_back_as_empty_list(
    notes_db, tmp_path, monkeypatch
):
    """老记录那一列是 NULL，必须回空数组而不是 None——前端那块提示区会 .map 上去。"""
    monkeypatch.chdir(tmp_path)
    from app.api.v1.execution import get_record_detail
    from app.services.exec_engine import ExecPlan, create_record, finalize

    ids = await _seed(notes_db)
    plan = ExecPlan(
        project_id=ids["project"], cases=[], case_map={}, target_type="case", target_id=1
    )
    out = {
        "passed": 1, "failed": 0, "skipped": 0, "duration_ms": 1,
        "results": [], "engine": "pytest",
    }
    record = await create_record(notes_db, plan, name="无提示", triggered_by="manual")
    await finalize(notes_db, record, plan, out, publish_sse=False, user_id=None)

    rid = record.id
    notes_db.expunge_all()
    reloaded = await notes_db.get(ExecutionRecord, rid)
    assert reloaded.notes is None, "没有提示时不该写一个空数组的 JSON 文本进去"
    detail = await get_record_detail(rid, _=None, db=notes_db)
    assert detail["data"]["notes"] == []


# ==================== 8. 清理 SQL 的 ${var} 与占位符闸门 ====================
def _sql_session(tmp_path, variables: dict) -> ExecSession:
    url = f"sqlite:///{(tmp_path / 'target.db').as_posix()}"
    session = ExecSession(cases=[], case_map={}, db_urls={7: url})
    session.runner.variables.update(variables)
    return session, url


def test_teardown_sql_renders_variables(tmp_path):
    """清理 SQL 里的 ${var} 必须渲染。

    典型写法就是 `DELETE FROM orders WHERE id = ${order_id}`；不渲染等于把字面量
    送进数据库，现场只看到一句跟业务无关的驱动语法错。证据是**库里真落下的那行值**。

    连 sqlite 目标库这件事本身也是证据：原先无条件给 connect_args 塞
    connect_timeout，sqlite3 不收这个键，connect 当场 TypeError。
    """
    from sqlalchemy import create_engine

    from app.runner.pytest_driver import run_postcondition

    session, url = _sql_session(tmp_path, {"order_id": "42"})
    engine = create_engine(url)
    with engine.begin() as conn:
        conn.execute(text("CREATE TABLE orders (id TEXT)"))
        conn.execute(text("INSERT INTO orders VALUES ('42'), ('7')"))

    res: dict = {}
    run_postcondition(
        session,
        {
            "post_language": "sql",
            "post_script": "DELETE FROM orders WHERE id = '${order_id}'",
            "post_db_conn_id": 7,
        },
        res,
    )

    assert res["teardown"]["status"] == "ok", res["teardown"]
    with engine.begin() as conn:
        left = [r[0] for r in conn.execute(text("SELECT id FROM orders"))]
    engine.dispose()
    assert left == ["7"], f"${{order_id}} 没被渲染，清理打空了：剩 {left}"


def test_teardown_sql_with_unresolved_placeholder_is_not_executed(tmp_path):
    """占位符没命中就不执行：拼出来的语句要么语法错、要么 WHERE 匹配不到任何行，
    两种都表现成"清理没生效"，真因（变量名写错）不在任何一条报文里。"""
    from sqlalchemy import create_engine

    from app.runner.pytest_driver import run_postcondition

    session, url = _sql_session(tmp_path, {})
    engine = create_engine(url)
    with engine.begin() as conn:
        conn.execute(text("CREATE TABLE orders (id TEXT)"))
        conn.execute(text("INSERT INTO orders VALUES ('42')"))

    res: dict = {}
    run_postcondition(
        session,
        {
            "post_language": "sql",
            "post_script": "DELETE FROM orders WHERE id = '${nobody}'",
            "post_db_conn_id": 7,
        },
        res,
    )

    assert res["teardown"]["status"] == "warn", res["teardown"]
    assert "${nobody}" in res["teardown"]["message"]
    with engine.begin() as conn:
        left = [r[0] for r in conn.execute(text("SELECT id FROM orders"))]
    engine.dispose()
    assert left == ["42"], "占位符未命中却照样执行了"


def test_teardown_sql_splits_before_rendering(tmp_path):
    """先按分号拆**原文**再逐条渲染：变量值里带分号时反过来会把一条语句劈成残句。"""
    from sqlalchemy import create_engine

    from app.runner.pytest_driver import run_postcondition

    session, url = _sql_session(tmp_path, {"name": "a;b"})
    engine = create_engine(url)
    with engine.begin() as conn:
        conn.execute(text("CREATE TABLE t (v TEXT)"))

    res: dict = {}
    run_postcondition(
        session,
        {
            "post_language": "sql",
            "post_script": "INSERT INTO t VALUES ('${name}')",
            "post_db_conn_id": 7,
        },
        res,
    )

    assert res["teardown"]["status"] == "ok", res["teardown"]
    with engine.begin() as conn:
        rows = [r[0] for r in conn.execute(text("SELECT v FROM t"))]
    engine.dispose()
    assert rows == ["a;b"], f"值里的分号把语句劈开了：{rows}"


def test_fixture_teardown_sql_goes_through_the_same_function(tmp_path):
    """夹具的清理 SQL 与用例级后置共用 run_postcondition，行为不分叉。"""
    from sqlalchemy import create_engine

    from app.runner.fixtures import run_fixtures_teardown

    session, url = _sql_session(tmp_path, {"order_id": "42"})
    engine = create_engine(url)
    with engine.begin() as conn:
        conn.execute(text("CREATE TABLE orders (id TEXT)"))
        conn.execute(text("INSERT INTO orders VALUES ('42')"))

    records = run_fixtures_teardown(
        session,
        [
            _fx(
                1,
                "下单夹具",
                teardown_kind="sql",
                teardown_script="DELETE FROM orders WHERE id = '${order_id}'",
                teardown_db_conn_id=7,
            )
        ],
    )

    assert [r["status"] for r in records] == ["ok"], records
    with engine.begin() as conn:
        left = [r[0] for r in conn.execute(text("SELECT id FROM orders"))]
    engine.dispose()
    assert left == []
