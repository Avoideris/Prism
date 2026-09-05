"""删报告 / 删执行记录时的磁盘产物清理（消灭孤儿 allure/html 目录）。

两个删除入口的清理**语义不同**，这组用例钉的就是这个差别，别把它们混成一套：

1. **删单条报告行**（`DELETE /reports/{id}` → `reports.delete_report`）——执行记录**还在**，
   只能清"为这条报告生成"的产物，**保留执行期拥有的产物**：
   - allure：删 `results/`（重建源）+ `html/`（报告），**留** `pytest-results/`（执行期
     `--alluredir` 写、归执行记录）。
   - native_html：删 `native.html`，**留**同目录 `report.html`（执行期 pytest-xhtml/兜底页）。
   - xhtml / builtin：`report.html` 归执行记录，一个字节都不动。
   - json：没有磁盘产物，删了不许报错。
   且产物按 record 号**共享**（多条同类型报告行指向同一份），删一条前先查同 record 同类型的
   兄弟行——还有兄弟就不清盘，免得把别人还在用的产物带走。

2. **删执行记录**（`DELETE /execution/records/{id}` → `execution.delete_record`）——父级都没了，
   整棵 `allure/record-N` 与 `html/record-N` 连同 `pytest-results/` 一起走。补的正是历史上
   "删记录只清 HTML、allure 攒成孤儿"那个缺口（见 test_project_purge 的注释）。

**磁盘隔离靠 autouse `monkeypatch.chdir(tmp_path)`**：被测的 purge 辅助全用相对根
（`reports_output/allure|html`，调用时才 abspath），chdir 一次性把它们挪进 tmp——否则
测试的 cwd 就是 backend/，那里真躺着开发机的报告目录，跑一次测试就把它删了。
"""
from __future__ import annotations

import os

import pytest
import pytest_asyncio
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

import app.models  # noqa: F401  注册全部模型，否则建表时 FK 找不到目标表
from app.api.v1.execution import delete_record
from app.api.v1.reports import delete_report
from app.core.exceptions import NotFoundError
from app.database import Base
from app.models.execution import ExecutionRecord, TestReport
from app.services.allure import ALLURE_ROOT
from app.services.html_report import report_path
from app.services.native_report import native_report_path


@pytest_asyncio.fixture
async def db(tmp_path):
    """文件库而非 :memory:：后者在 aiosqlite 下走 StaticPool，事务隔离是假的。

    `expire_on_commit=False`：直接调路由函数、绕过 DI，commit 后还要读回属性。
    """
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'reports.db'}")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    async with async_sessionmaker(engine, expire_on_commit=False)() as session:
        yield session
    await engine.dispose()


@pytest.fixture(autouse=True)
def isolate_disk(tmp_path, monkeypatch):
    """把工作目录挪进 tmp——purge 辅助的相对根（reports_output/*）跟着落到 tmp 里。

    **autouse 是刻意的**：漏一个用例，那个用例就会拿开发机 backend/reports_output 下
    真实的报告目录当靶子。db 用的是绝对路径的 sqlite 文件，不受 chdir 影响。
    """
    monkeypatch.chdir(tmp_path)
    return tmp_path


# ---- 造数辅助 -------------------------------------------------------------

def _allure_base(record_id: int) -> str:
    return os.path.join(ALLURE_ROOT, f"record-{record_id}")


def _touch(path: str, content: str = "x") -> str:
    """建一个带内容的文件（连带父目录），返回其路径。"""
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        f.write(content)
    return path


async def _mk_record(db, name: str = "执行 1 个用例") -> ExecutionRecord:
    """一条执行记录。project_id 随便给（本机 SQLite FK 不生效，无需真 Project）。"""
    rec = ExecutionRecord(project_id=1, name=name, target_id=1)
    db.add(rec)
    await db.flush()
    return rec


async def _mk_report(db, record_id: int, report_type: str, report_path=None) -> TestReport:
    rep = TestReport(record_id=record_id, report_type=report_type, report_path=report_path)
    db.add(rep)
    await db.flush()
    return rep


async def _report_count(db) -> int:
    return (await db.execute(select(func.count()).select_from(TestReport))).scalar_one()


# ---- 删单条报告行：allure --------------------------------------------------

async def test_allure_last_of_type_purges_generated_keeps_pytest_results(db):
    """删最后一条 allure 报告行：results/ + html/ 清掉，pytest-results/ 必须留下。

    pytest-results/ 是执行期 --alluredir 写的、归执行记录；执行记录还在，误删了它
    就再也重建不出兜底源。这是本改动最要命的一条边界。
    """
    rec = await _mk_record(db)
    rep = await _mk_report(db, rec.id, "allure")
    await db.commit()

    base = _allure_base(rec.id)
    _touch(os.path.join(base, "results", "abc-result.json"))
    _touch(os.path.join(base, "html", "index.html"))
    _touch(os.path.join(base, "pytest-results", "def-result.json"))

    resp = await delete_report(report_id=rep.id, _=None, db=db)
    await db.commit()

    assert resp["code"] == 200
    assert not os.path.exists(os.path.join(base, "results")), "重建源 results/ 应随报告行删掉"
    assert not os.path.exists(os.path.join(base, "html")), "报告 html/ 应随报告行删掉"
    assert os.path.exists(os.path.join(base, "pytest-results")), "执行期 pytest-results/ 不该被报告行删除带走"
    assert await db.get(TestReport, rep.id) is None


async def test_allure_with_sibling_keeps_artifacts_until_last(db):
    """同 record 有两条 allure 报告行时，删其中一条不清盘——产物还被兄弟引用着。

    坏样子：删第一条就把 results/html 带走，第二条报告一打开就 404。
    """
    rec = await _mk_record(db)
    rep1 = await _mk_report(db, rec.id, "allure")
    rep2 = await _mk_report(db, rec.id, "allure")
    await db.commit()

    base = _allure_base(rec.id)
    _touch(os.path.join(base, "results", "abc-result.json"))
    _touch(os.path.join(base, "html", "index.html"))

    # 删第一条：兄弟（rep2）还在 → 不碰盘
    await delete_report(report_id=rep1.id, _=None, db=db)
    await db.commit()
    assert os.path.exists(os.path.join(base, "results")), "还有兄弟报告行，results/ 不该被清"
    assert os.path.exists(os.path.join(base, "html")), "还有兄弟报告行，html/ 不该被清"
    assert await db.get(TestReport, rep2.id) is not None

    # 删第二条（最后一条）：这才清盘
    await delete_report(report_id=rep2.id, _=None, db=db)
    await db.commit()
    assert not os.path.exists(os.path.join(base, "results"))
    assert not os.path.exists(os.path.join(base, "html"))
    assert await _report_count(db) == 0


# ---- 删单条报告行：native_html --------------------------------------------

async def test_native_html_last_of_type_removes_native_keeps_report_html(db):
    """删原生报告行：只删 native.html，同目录的 report.html（执行期产物）必须留下。"""
    rec = await _mk_record(db)
    rep = await _mk_report(db, rec.id, "native_html")
    await db.commit()

    native = native_report_path(rec.id)   # html/record-N/native.html
    exec_html = report_path(rec.id)        # html/record-N/report.html（执行期）
    _touch(native)
    _touch(exec_html)

    await delete_report(report_id=rep.id, _=None, db=db)
    await db.commit()

    assert not os.path.exists(native), "native.html 应随原生报告行删掉"
    assert os.path.exists(exec_html), "执行期 report.html 不该被原生报告行删除带走"
    assert await db.get(TestReport, rep.id) is None


# ---- 删单条报告行：xhtml / builtin / json ---------------------------------

@pytest.mark.parametrize("report_type", ["xhtml", "builtin"])
async def test_execution_owned_html_survives_report_row_delete(db, report_type):
    """xhtml / builtin 报告行删除时，report.html 归执行记录，一个字节都不动。"""
    rec = await _mk_record(db)
    rep = await _mk_report(db, rec.id, report_type)
    await db.commit()

    exec_html = report_path(rec.id)
    _touch(exec_html)

    await delete_report(report_id=rep.id, _=None, db=db)
    await db.commit()

    assert os.path.exists(exec_html), f"{report_type} 报告行删除不该动执行期 report.html"
    assert await db.get(TestReport, rep.id) is None


async def test_json_report_delete_is_noop_on_disk(db):
    """json 报告无磁盘产物：删了不许报错，行照常消失。"""
    rec = await _mk_record(db)
    rep = await _mk_report(db, rec.id, "json", report_path=None)
    await db.commit()

    resp = await delete_report(report_id=rep.id, _=None, db=db)
    await db.commit()

    assert resp["code"] == 200
    assert await db.get(TestReport, rep.id) is None


# ---- 删执行记录：整棵目录都走（含 pytest-results） ------------------------

async def test_delete_record_removes_both_trees_including_pytest_results(db):
    """删执行记录：allure/record-N 与 html/record-N 整棵消失，pytest-results 不例外。

    这是与"删单条报告行"相反的一头——父级都没了，执行期产物也没有理由留着。
    """
    rec = await _mk_record(db)
    await db.commit()

    allure_base = _allure_base(rec.id)
    html_base = os.path.dirname(report_path(rec.id))  # html/record-N（abspath 的父目录）
    _touch(os.path.join(allure_base, "results", "a-result.json"))
    _touch(os.path.join(allure_base, "html", "index.html"))
    _touch(os.path.join(allure_base, "pytest-results", "b-result.json"))
    _touch(report_path(rec.id))            # 执行期 report.html
    _touch(native_report_path(rec.id))     # 原生 native.html

    resp = await delete_record(record_id=rec.id, _=None, db=db)
    await db.commit()

    assert resp["code"] == 200
    assert not os.path.exists(allure_base), "删记录应清掉整棵 allure/record-N（含 pytest-results）"
    assert not os.path.exists(html_base), "删记录应清掉整棵 html/record-N"
    assert await db.get(ExecutionRecord, rec.id) is None


# ---- 早退不碰盘 -----------------------------------------------------------

async def test_missing_report_is_404(db):
    """报告不存在 → NotFoundError，且不碰任何磁盘（早退在 db.delete / 清盘之前）。"""
    with pytest.raises(NotFoundError):
        await delete_report(report_id=999, _=None, db=db)
