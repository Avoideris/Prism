"""删项目的级联清理（§3.5）：预览的数字必须等于真删掉的东西，且**只**删这个项目的。

用户报障（2026-08-20）：删掉项目后，用例 / 接口 / 报告全留在库里 —— 各表都写了
``ondelete="CASCADE"``，但本机 SQLite 默认不开 ``PRAGMA foreign_keys``，DB 级级联整条是死的。
留下来不只是占空间：SQLite 复用被删的 id，下一个拿到同一个 project_id 的新项目会凭空
继承这批孤儿（页面上表现为"刚建的空项目里已经有用例了"）。

所以这一组钉的是四种**静默**坏法，不是"能不能删掉"：

1. **删不干净**：某张表漏在 `_STEPS` 外，或子表删在父表之后（那时父行已经没了，
   按 project_id 反查不到，行却还在表里）。用"全表行数"对账，不用带 where 的计数
   —— 后者在父行已删的情况下一定返回 0，会把漏删测成通过。
2. **删过界**：把别的项目的数据一起带走。邻居项目按 id 逐张表核对。
3. **预览数 ≠ 实删数**：弹窗上的清单是用户做决定的唯一依据，两者必须来自同一份定义。
4. **顺着 logs 里的 path 乱删文件**：logs 是执行期写进去的数据，无条件 `os.remove`
   等于把"删项目"做成任意文件删除入口。

另外磁盘根目录**必须**在每个用例里改到 tmp（见 `isolate_disk`）：真实 record-1 的报告目录
就躺在 backend/reports_output 下，不隔离的话跑一次测试就把开发机的报告删了。
"""
from __future__ import annotations

import json
import os

import pytest
import pytest_asyncio
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

import app.models  # noqa: F401  注册全部模型，否则建表时 FK 找不到目标表
from app.config import settings
from app.core.exceptions import NotFoundError
from app.database import Base
from app.models.execution import (
    CiTrigger,
    ExecutionRecord,
    NotifyConfig,
    PerfPlan,
    PerfResult,
    PerfThreadGroup,
    ScheduleTask,
    TestReport,
)
from app.models.notification import (
    CATEGORY_AI_CHAT,
    CATEGORY_EXECUTION,
    LEVEL_SUCCESS,
    Notification,
)
from app.models.project import DBConnection, Environment, ParamDataset, Project, Variable
from app.models.testdesign import (
    Api,
    ApiFixture,
    ApiModule,
    CaseFolder,
    Element,
    ElementPage,
    Suite,
    SuiteItem,
    TestCase,
    TestScript,
)
from app.services.project_purge import (
    _STEPS,
    collect_impact,
    purge_project,
    screenshot_files,
)

# 本文件自己列一遍要清空的表，**不**从 `_STEPS` 派生。
# 顺着 `_STEPS` 循环的话，谁把一张表从 `_STEPS` 里删掉，这张表就同时退出了被检查的范围
# —— 漏删被测成通过。下面 `test_steps_cover_exactly_the_tables_this_test_seeds`
# 反过来保证这份清单不会比 `_STEPS` 少。
_TABLES: tuple[tuple[str, object], ...] = (
    ("notifications", Notification),
    ("test_reports", TestReport),
    ("schedule_tasks", ScheduleTask),
    ("execution_records", ExecutionRecord),
    ("perf_results", PerfResult),
    ("perf_thread_groups", PerfThreadGroup),
    ("perf_plans", PerfPlan),
    ("suite_items", SuiteItem),
    ("suites", Suite),
    ("test_cases", TestCase),
    ("case_folders", CaseFolder),
    ("elements", Element),
    ("element_pages", ElementPage),
    ("api_fixtures", ApiFixture),
    ("apis", Api),
    ("api_modules", ApiModule),
    ("test_scripts", TestScript),
    ("param_datasets", ParamDataset),
    ("variables", Variable),
    ("db_connections", DBConnection),
    ("ci_triggers", CiTrigger),
    ("notify_configs", NotifyConfig),
    ("environments", Environment),
)


@pytest_asyncio.fixture
async def db(tmp_path):
    """文件库而非 :memory:：后者在 aiosqlite 下走 StaticPool，事务隔离是假的。"""
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'purge.db'}")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    async with async_sessionmaker(engine, expire_on_commit=False)() as session:
        yield session
    await engine.dispose()


@pytest.fixture(autouse=True)
def isolate_disk(tmp_path, monkeypatch):
    """把报告根与截图根挪进 tmp。

    **autouse 是刻意的**：被测代码用相对路径（``reports_output/html/record-N``），
    而测试的 cwd 就是 backend/，那里真躺着开发机的报告目录和几十兆截图。少patch一个用例，
    这份测试自己就成了删数据的工具。

    用 ``chdir`` 而不是 patch 模块常量：报告根的**唯一来源**是
    `services/report_lifecycle.REPORT_ROOTS`（§1.6），它把 html/allure/perf 三支收在一处，
    不再是 project_purge 模块上那两个可 patch 的属性。chdir 对三支同时生效，也与
    `test_report_delete_cleanup.py` 的隔离方式一致——两处手法不同的话，总有一处会在
    某次改动后悄悄失效，而失效的代价是删掉开发机的真实报告目录。
    """
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(settings, "UPLOAD_DIR", str(tmp_path / "uploads"))
    return tmp_path


def _report_dir(key: str, name: str) -> str:
    """按报告族在 tmp 里定位一个报告目录（根与命名都取自 report_lifecycle，不手写）。"""
    from app.services.report_lifecycle import report_root

    return os.path.join(report_root(key).abs_path, name)


def _shots_dir() -> str:
    path = os.path.join(settings.UPLOAD_DIR, "ui-screenshots")
    os.makedirs(path, exist_ok=True)
    return path


def _logs_with_shots(paths: list[str]) -> str:
    """一条执行记录的 logs：结构照 ui_runner 实际写的那样（results→steps→artifacts）。"""
    return json.dumps(
        [
            {
                "case_id": 1,
                "steps": [
                    {"action": "click", "artifacts": [{"type": "screenshot", "path": p}]}
                    for p in paths
                ],
            }
        ]
    )


async def _seed(db, name: str, *, shots: list[str] | None = None) -> dict[str, int]:
    """给一个项目铺满 `_STEPS` 里的每一张表，返回各行 id。

    每张表都得有行：一张表没数据，"漏删了这张表"这件事就测不出来。
    """
    proj = Project(name=name)
    db.add(proj)
    await db.flush()
    pid = proj.id

    env = Environment(project_id=pid, name="测试环境", base_url="http://127.0.0.1")
    module = ApiModule(project_id=pid, name="用户模块")
    page = ElementPage(project_id=pid, name="登录页")
    conn = DBConnection(
        project_id=pid,
        name="被测库",
        dialect="sqlite",
        host="127.0.0.1",
        port=0,
        username="u",
        password="p",
        database="d",
    )
    dataset = ParamDataset(project_id=pid, name="登录数据", rows='[{"id":1,"values":{}}]')
    db.add_all([env, module, page, conn, dataset])
    await db.flush()

    api = Api(project_id=pid, module_id=module.id, name="登录接口", path="/login")
    element = Element(page_id=page.id, name="用户名输入框", locator_value="//input[@id='u']")
    script = TestScript(project_id=pid, name="登录前置", content="pass")
    var = Variable(project_id=pid, name="token", value="abc")
    notify = NotifyConfig(project_id=pid, name="钉钉群", channel="dingtalk", config="{}")
    ci = CiTrigger(project_id=pid, name="流水线", token=f"tok-{name}", target_id=1)
    db.add_all([api, element, script, var, notify, ci])
    await db.flush()

    folder = CaseFolder(project_id=pid, name="首页")
    db.add(folder)
    await db.flush()
    case = TestCase(project_id=pid, folder_id=folder.id, name="登录成功", api_id=api.id, param_dataset_id=dataset.id)
    suite = Suite(project_id=pid, name="回归套件")
    plan = PerfPlan(project_id=pid, name="登录压测")
    # 接口夹具同时引用 apis 与 db_connections：这两条引用是它必须排在两张父表之前的原因
    fixture = ApiFixture(
        project_id=pid,
        name="登录夹具",
        scope="session",
        setup_kind="api",
        setup_api_id=api.id,
        teardown_kind="sql",
        teardown_script="DELETE FROM orders",
        teardown_db_conn_id=conn.id,
    )
    record = ExecutionRecord(
        project_id=pid, name="第一次执行", target_id=1, logs=_logs_with_shots(shots or [])
    )
    db.add_all([case, suite, plan, fixture, record])
    await db.flush()

    # 压测结果单独留个引用：`test_disk_artifacts_go_with_the_project` 要按它的 id
    # 造 reports_output/perf/result-N（§1.6 补的那一支）。
    perf_result = PerfResult(plan_id=plan.id, tps=120)
    db.add_all(
        [
            SuiteItem(suite_id=suite.id, case_id=case.id),
            PerfThreadGroup(plan_id=plan.id, name="50 并发"),
            perf_result,
            TestReport(record_id=record.id, report_type="allure"),
            # 定时任务带上 env_id：这条引用正是它必须排在 environments 之前的原因，
            # 不填的话"顺序错了"在 MySQL 上才炸，这里测不出来。
            ScheduleTask(project_id=pid, name="每日回归", env_id=env.id,
                         last_record_id=record.id),
            # execution 类通知指向本项目的执行记录。source_id 上没有外键，
            # 所以它是否被清掉完全取决于 _STEPS 有没有这一步。
            Notification(user_id=1, category=CATEGORY_EXECUTION, level=LEVEL_SUCCESS,
                         title=f"{name} 执行完成", source_id=record.id),
        ]
    )
    await db.commit()
    return {
        "project": pid,
        "api": api.id,
        "fixture": fixture.id,
        "case": case.id,
        "suite": suite.id,
        "dataset": dataset.id,
        "conn": conn.id,
        "record": record.id,
        "plan": plan.id,
        "perf_result": perf_result.id,
    }


async def _table_totals(db) -> dict[str, int]:
    """每张表的**全表**行数。带 where 的计数在父行已删时会假装 0，只有全表数能验漏删。"""
    return {
        key: (await db.execute(select(func.count()).select_from(model))).scalar_one()
        for key, model in _TABLES
    }


async def test_preview_matches_what_is_actually_deleted(db):
    """预览清单 == 删除返回的清单：用户是照着弹窗上的数字按下"确认删除"的。

    两份定义各写一份的坏样子是"预览 3 条、删完还剩 2 条"，而且没有任何报错。
    """
    a = await _seed(db, "甲项目")

    preview = await collect_impact(db, a["project"])
    result = await purge_project(db, a["project"])

    assert preview.items == result.items
    assert preview.total == result.total > 0
    assert result.project_name == "甲项目"
    # 每条都得有中文标签（直接上弹窗）和唯一 key（前端拿它做 list key）
    keys = [i["key"] for i in result.items]
    assert len(keys) == len(set(keys))
    assert all(i["label"] and i["count"] > 0 for i in result.items)


async def test_every_counted_row_really_leaves_the_table(db):
    """全表行数少掉的，正好等于预览报出来的数 —— 不多不少。

    这条同时管两头：漏删（表里还剩着）和删过界（把邻居的行也带走了）。
    对账用全表数而不是 ``where project_id=...``：子表删在父表之后的话，父行没了，
    带 where 的计数返回 0，孤儿行却好好躺在表里 —— 那种漏删只有全表数能看见。
    """
    a = await _seed(db, "甲项目")
    b = await _seed(db, "乙项目")

    before = await _table_totals(db)
    result = await purge_project(db, a["project"])
    after = await _table_totals(db)

    purged = {i["key"]: i["count"] for i in result.items}
    for key, model in _TABLES:
        expected = before[key] - purged.get(key, 0)
        assert after[key] == expected, (
            f"{key} 对不上：删前 {before[key]}、"
            f"报告删了 {purged.get(key, 0)}、实际剩 {after[key]}"
        )
        # 两个项目一样铺满，所以每张表都该只剩邻居那一行 —— 谁都没被漏下，谁都没被多删
        assert after[key] == 1, f"{key} 剩 {after[key]} 行，应当只剩乙项目的 1 行"

    assert (await db.execute(select(Project.id))).scalars().all() == [b["project"]]

async def test_schedule_tasks_stop_firing_after_the_project_is_gone(db):
    """删项目必须带走它的定时任务 —— 这是本组里后果最重的一条。

    漏删的表现不是"库里多几行垃圾"：调度循环只按 ``enabled`` + ``next_run_at`` 抓
    到期任务，不校验项目是否还在。所以一条留下来的定时任务会继续按点真的执行，
    在一个用户认为已经删掉的项目上产生新的执行记录。

    顺带钉住 ``env_id`` 那条引用：生产是 MySQL，而 ``schedule_tasks.env_id`` 是
    指向 ``environments`` 的外键且没写 ``ondelete``。定时任务这一步排到
    ``environments`` 后面的话，MySQL 会在删环境时报约束错、**整个删除事务失败**，
    表现为"删项目按钮点了没反应"。本机 SQLite 外键是关的，测不出那个报错，
    所以这里只能靠步骤顺序断言来守。
    """
    a = await _seed(db, "甲项目")
    b = await _seed(db, "乙项目")

    await purge_project(db, a["project"])

    alive = (await db.execute(select(ScheduleTask.project_id))).scalars().all()
    assert alive == [b["project"]], "甲项目的定时任务还在，删掉的项目会继续按点触发"

    order = [s.key for s in _STEPS]
    assert order.index("schedule_tasks") < order.index("environments"), (
        "schedule_tasks 必须排在 environments 之前：env_id 是无 ondelete 的外键，"
        "MySQL 上顺序颠倒会让整个删除事务失败"
    )


async def test_execution_notifications_are_cleared_but_ai_chat_ones_are_not(db):
    """通知按 (category, source_id) 两个字段定位，不能只按 source_id。

    ``notifications.source_id`` 上刻意没有外键（原设计"通知是流水账而非投影"），
    代价是删项目不会带走它们，铃铛里留一串点进去 404 的死链。

    但补这一步时有个更坏的坑：``source_id`` 在 ``execution`` 与 ``ai_chat`` 两类里
    是**两个独立的命名空间**（一个是 execution_records.id，一个是会话 id）。只按
    source_id 删，就会把编号恰好相同的 AI 会话通知一起干掉 —— 那是删项目静默损坏
    无关数据，比留下死链严重。这里刻意构造一条撞号的 ai_chat 通知来守这个边界。
    """
    a = await _seed(db, "甲项目")
    record_id = a["record"]

    # 撞号：category 不同，source_id 与被删记录完全相同
    db.add(
        Notification(
            user_id=1,
            category=CATEGORY_AI_CHAT,
            level=LEVEL_SUCCESS,
            title="AI 会话回复",
            source_id=record_id,
        )
    )
    await db.commit()

    result = await purge_project(db, a["project"])

    purged = {i["key"]: i["count"] for i in result.items}
    assert purged["notifications"] == 1, "只该删掉 execution 那一条"

    left = (
        await db.execute(select(Notification.category, Notification.source_id))
    ).all()
    assert left == [(CATEGORY_AI_CHAT, record_id)], (
        "撞号的 ai_chat 通知被误删了：删项目不能碰另一个命名空间的数据"
    )


async def test_new_steps_show_up_in_both_the_preview_and_the_deletion(db):
    """两个新步骤必须在预览与删除两条路径上都出现，且数字一致。

    单独钉这两个 key 而不只依赖上面的泛化对账：泛化对账是按 `_TABLES` 循环的，
    而 `_TABLES` 是这个文件自己维护的清单。万一有人把某一步从 `_STEPS` 和
    `_TABLES` 里一起删掉，泛化对账会跟着一起"通过"。这条写死表名，删不掉。
    """
    a = await _seed(db, "甲项目")

    preview = {i["key"]: i["count"] for i in (await collect_impact(db, a["project"])).items}
    result = {i["key"]: i["count"] for i in (await purge_project(db, a["project"])).items}

    for key in ("schedule_tasks", "notifications"):
        assert preview.get(key) == 1, f"预览里没有 {key}，弹窗会少报一类要删的东西"
        assert result.get(key) == 1, f"删除结果里没有 {key}"




def test_steps_cover_exactly_the_tables_this_test_seeds():
    """`_STEPS` 与本文件的 `_TABLES` 必须一一对应。

    多出来的（新加了一张表）→ 上面的用例没给它铺数据，"能不能删掉"其实没被测；
    少掉的（有人删了一步）→ 那张表的数据从此留在库里，而计数循环再也不会碰它。
    两种都得当场喊出来，所以这条不是形式主义。
    """
    assert sorted(s.key for s in _STEPS) == sorted(k for k, _ in _TABLES)


async def test_neighbour_project_rows_are_untouched(db):
    """邻居项目的行按 id 逐张表核对：不能只看"还剩 1 行"，得是**它自己那一行**。"""
    a = await _seed(db, "甲项目")
    b = await _seed(db, "乙项目")

    await purge_project(db, a["project"])

    for model, key in (
        (TestCase, "case"),
        (Suite, "suite"),
        (Api, "api"),
        (ApiFixture, "fixture"),
        (ParamDataset, "dataset"),
        (DBConnection, "conn"),
        (ExecutionRecord, "record"),
        (PerfPlan, "plan"),
    ):
        left = (await db.execute(select(model.id))).scalars().all()
        assert left == [b[key]], f"{model.__tablename__} 剩下的不是乙项目的行：{left}"


async def test_cross_project_references_are_cleared_not_deleted(db):
    """别的项目引用了本项目的资源：把引用**置空**，不能连人家的用例一起删。

    这些字段在 MySQL 上是真外键，不置空删本体会直接撞外键报错（本机 SQLite 不报，
    所以只能靠这条用例把它钉住）。
    """
    a = await _seed(db, "甲项目")
    b = await _seed(db, "乙项目")

    neighbour = await db.get(TestCase, b["case"])
    neighbour.api_id = a["api"]
    neighbour.param_dataset_id = a["dataset"]
    neighbour.param_row_ids = "[1]"
    neighbour.db_conn_id = a["conn"]
    neighbour.post_db_conn_id = a["conn"]
    neighbour.pre_ref_case_id = a["case"]
    neighbour_dataset = await db.get(ParamDataset, b["dataset"])
    neighbour_dataset.db_conn_id = a["conn"]
    await db.commit()

    await purge_project(db, a["project"])
    await db.commit()

    row = (
        await db.execute(
            select(
                TestCase.api_id,
                TestCase.param_dataset_id,
                TestCase.param_row_ids,
                TestCase.db_conn_id,
                TestCase.post_db_conn_id,
                TestCase.pre_ref_case_id,
            ).where(TestCase.id == b["case"])
        )
    ).first()
    assert row is not None, "邻居项目的用例被连带删掉了"
    assert list(row) == [None] * 6, f"引用没清干净：{row}"
    assert (
        await db.execute(select(ParamDataset.db_conn_id).where(ParamDataset.id == b["dataset"]))
    ).scalar_one() is None


async def test_disk_artifacts_go_with_the_project(db, isolate_disk):
    """报告目录（HTML + Allure + **Perf** 三支）和 UI 截图一起删，并计入预览清单。

    Allure 那支是特意点出来的：删单条执行记录的老路径只清了 HTML 目录，
    磁盘上攒了 43 个无主的 allure/record-N。

    Perf 那支是 §1.6 补的：它长期不在 `_disk_targets` 里——删项目不清、预览也不提，
    用户完全看不到这笔磁盘账（压测报告里有 request_samples 全文，单次就能到几十 MB）。
    """
    shots_dir = _shots_dir()
    kept, gone = os.path.join(shots_dir, "keep.png"), os.path.join(shots_dir, "gone.png")
    for path in (kept, gone):
        with open(path, "wb") as fh:
            fh.write(b"png")

    a = await _seed(db, "甲项目", shots=[gone])
    html_dir = _report_dir("html", f"record-{a['record']}")
    allure_dir = _report_dir("allure", f"record-{a['record']}")
    perf_dir = _report_dir("perf", f"result-{a['perf_result']}")
    for d in (html_dir, allure_dir, perf_dir):
        os.makedirs(d, exist_ok=True)
        with open(os.path.join(d, "report.html"), "w", encoding="utf-8") as fh:
            fh.write("<html>报告</html>")

    result = await purge_project(db, a["project"])

    counts = {i["key"]: i["count"] for i in result.items}
    assert counts["report_dirs"] == 3, "HTML / Allure / Perf 三支目录都该算进去"
    assert counts["screenshots"] == 1
    assert not os.path.exists(html_dir) and not os.path.exists(allure_dir)
    assert not os.path.exists(perf_dir), "压测报告目录没跟着项目走（§1.6）"
    assert not os.path.exists(gone), "被引用的截图没删掉"
    assert os.path.exists(kept), "没被这个项目引用的截图不该受影响"


async def test_missing_project_is_404(db):
    """项目不存在直接 404，别让弹窗显示一份空清单当成"没有关联数据"。"""
    with pytest.raises(NotFoundError):
        await collect_impact(db, 999)
    with pytest.raises(NotFoundError):
        await purge_project(db, 999)


def test_child_tables_are_deleted_before_their_parents():
    """`_STEPS` 的顺序：子表必须排在父表前面。

    本机 SQLite 上外键没生效，顺序错了照样"通过"；生产是 MySQL，那里删父表前
    没清子表就是一个 IntegrityError —— 只有真删上生产才会发现。所以在这里钉住顺序。
    """
    order = {step.key: i for i, step in enumerate(_STEPS)}
    for child, parent in (
        ("test_reports", "execution_records"),
        ("perf_results", "perf_plans"),
        ("perf_thread_groups", "perf_plans"),
        ("suite_items", "suites"),
        ("suite_items", "test_cases"),
        ("elements", "element_pages"),
        ("apis", "api_modules"),
        # 夹具的 setup/teardown 指向 apis、清理 SQL 指向 db_connections
        ("api_fixtures", "apis"),
        ("api_fixtures", "db_connections"),
    ):
        assert order[child] < order[parent], f"{child} 必须删在 {parent} 之前"


def test_screenshot_paths_outside_the_upload_dir_are_ignored(isolate_disk):
    """只认落在 uploads/ui-screenshots 下的路径。

    logs 是执行期写进去的数据。照着里面的 ``path`` 无条件删，等于把"删项目"做成
    一个任意文件删除的入口（`../` 往上爬、绝对路径、别的盘符都算）。
    """
    inside = os.path.join(settings.UPLOAD_DIR, "ui-screenshots", "shot.png")
    outside = [
        os.path.join(settings.UPLOAD_DIR, "ui-screenshots", "..", "..", "atp_dev.db"),
        r"C:\Windows\win.ini",
        "/etc/passwd",
        str(isolate_disk / "别的地方.png"),
    ]

    found = screenshot_files(_logs_with_shots([inside, *outside]))

    assert found == [os.path.abspath(inside)], f"越界路径被收进来了：{found}"


def test_broken_logs_do_not_block_deletion():
    """logs 是坏 JSON / 不是数组 / 是空的：一律当"没有截图"，别让删项目卡在这上面。"""
    for logs in (None, "", "not json", "{}", "[1, 2]", '[{"steps": null}]'):
        assert screenshot_files(logs) == []
