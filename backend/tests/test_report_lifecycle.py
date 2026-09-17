"""报告产物的落盘生命周期（§1.6）：三支报告的根、孤儿判定、清理。

**这一组要钉的核心事实**：报告不止 html 与 allure 两支，还有 **perf**
（``reports_output/perf/result-N``）。它长期掉在所有清理路径之外——删项目不清、
存量维护脚本也不扫。成因很朴素：html/allure 那两支各有成对的 ``purge_report``，
一看就知道要一起改；perf 那支的清理散在 ``perf.py`` 的几个删除端点里，谁也没把
"删项目"和它联系起来。

判据的关键是**目录名编码了归属 id**（``record-N`` / ``result-N``），所以"主人还在不在"
不需要查 ``report_path``。`record_purge.purge_orphans` 的旧注释断言"磁盘此刻已无从查起"，
那句话是错的，也是存量清理一直没做的原因之一。

磁盘隔离与 `test_report_delete_cleanup.py` 同款：autouse ``chdir(tmp_path)``。本模块的
根路径**在读的时候才算 abspath**，所以 chdir 真的能把它挪走——这条本身也有一条用例守着
（`test_roots_are_resolved_lazily_so_tests_cannot_touch_the_real_dirs`）。
"""
from __future__ import annotations

import os
from pathlib import Path

import pytest
import pytest_asyncio
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

import app.models  # noqa: F401  注册全部模型，否则建表时 FK 找不到目标表
from app.database import Base
from app.models.execution import ExecutionRecord, PerfPlan, PerfResult
from app.services import report_lifecycle as rl


@pytest_asyncio.fixture
async def db(tmp_path):
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'lifecycle.db'}")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    async with async_sessionmaker(engine, expire_on_commit=False)() as session:
        yield session
    await engine.dispose()


@pytest.fixture(autouse=True)
def isolate_disk(tmp_path, monkeypatch):
    """把 CWD 挪进 tmp，`reports_output/*` 跟着落进去。

    **autouse 是刻意的**：漏一个用例，它就会拿开发机 ``backend/reports_output`` 下
    真实的报告目录当靶子——而本文件里有几条是**真删**的用例。
    """
    monkeypatch.chdir(tmp_path)
    return tmp_path


def _mkdir(root_key: str, name: str, content: str = "x") -> str:
    """在指定报告族的根下造一个目录（带一个文件，确保非空）。"""
    base = os.path.join(rl.report_root(root_key).abs_path, name)
    os.makedirs(base, exist_ok=True)
    with open(os.path.join(base, "index.html"), "w", encoding="utf-8") as f:
        f.write(content)
    return base


# ==================== 1. 三支报告都要在册 ====================


def test_all_three_report_families_are_declared():
    """html / allure / perf 三支都必须在 `REPORT_ROOTS` 里。

    这条是 §1.6 的**回潮守卫**：把 perf 那一项删掉，删项目与存量清理会立刻又漏掉它，
    而症状是"磁盘慢慢变大、没有任何报错"——最不容易被发现的一类退化。
    """
    keys = {r.key for r in rl.REPORT_ROOTS}
    assert keys == {"html", "allure", "perf"}, f"报告族少了：{keys}"

    perf = rl.report_root("perf")
    assert perf.prefix == "result-", "压测报告目录是 result-N，不是 record-N"
    assert perf.owner == "perf_results", "压测报告的主人是 perf_results，不是执行记录"


def test_every_root_is_owned_by_a_known_table():
    """owner 只允许那两张表——写错表名会让孤儿判定静默失效（拿错 id 集合比）。"""
    assert {r.owner for r in rl.REPORT_ROOTS} == {"execution_records", "perf_results"}


def test_unknown_family_raises_instead_of_returning_none():
    """族名写错要立刻报错。回 None 会让调用方把"不认识"当成"没有产物"，静默漏清。"""
    with pytest.raises(ValueError) as ei:
        rl.report_root("junit")
    assert "junit" in str(ei.value)


# ==================== 2. 目录名解析 ====================


def test_iter_report_dirs_skips_anything_not_prefixed_numeric():
    """只认 ``<prefix><数字>``：手放的 README、``record-abc``、同名**文件**都要跳过。

    根目录不是我们的专属地盘（开发机上就有人手放的目录），为它们抛错会让整个清理停摆。
    """
    base = rl.report_root("html").abs_path
    os.makedirs(base, exist_ok=True)
    _mkdir("html", "record-1")
    _mkdir("html", "record-2")
    _mkdir("html", "record-abc")     # id 不是数字
    _mkdir("html", "notes")          # 前缀不对
    with open(os.path.join(base, "record-3"), "w", encoding="utf-8") as f:
        f.write("我是个文件，不是目录")

    got = rl.iter_report_dirs(rl.report_root("html"))
    assert [i for i, _ in got] == [1, 2], f"应只认 record-1/record-2，实际 {got}"


def test_missing_root_is_not_an_error():
    """根目录不存在（从没生成过任何报告）是正常状态，不是错误。"""
    assert rl.iter_report_dirs(rl.report_root("perf")) == []
    assert rl.orphan_report_dirs([], []) == []


# ==================== 3. 孤儿判定 ====================


def test_orphan_dirs_covers_all_three_families():
    """三支报告的无主目录都要被报出来——**含 perf**（这正是 §1.6 修的那一支）。"""
    _mkdir("html", "record-1")     # 活着
    _mkdir("html", "record-7")     # 孤儿
    _mkdir("allure", "record-1")   # 活着
    _mkdir("allure", "record-9")   # 孤儿
    _mkdir("perf", "result-3")     # 活着
    _mkdir("perf", "result-8")     # 孤儿

    orphans = {os.path.basename(p) for p in rl.orphan_report_dirs({1}, {3})}

    assert orphans == {"record-7", "record-9", "result-8"}, orphans


def test_perf_and_record_ids_do_not_cross_contaminate():
    """执行记录 id=5 活着**不能**保住 ``perf/result-5``——两张表的 id 空间无关。

    把两族共用一个 id 集合是个很容易犯的错（都叫"id"），症状是压测孤儿永远清不掉。
    """
    _mkdir("html", "record-5")
    _mkdir("perf", "result-5")

    orphans = {os.path.basename(p) for p in rl.orphan_report_dirs({5}, set())}

    assert orphans == {"result-5"}, orphans


def test_existing_dirs_only_return_what_is_on_disk():
    """只回**当下真实存在**的目录：删项目的影响预览要拿它显示"将清理 N 个报告目录"，
    把不存在的路径也算进去，弹窗上的数就对不上磁盘了。"""
    _mkdir("html", "record-1")
    _mkdir("perf", "result-2")

    assert [os.path.basename(p) for p in rl.existing_report_dirs([1, 999])] == ["record-1"]
    assert [os.path.basename(p) for p in rl.existing_perf_dirs([2, 999])] == ["result-2"]


def test_existing_report_dirs_covers_html_and_allure():
    """`existing_report_dirs` 是 html + allure 两支的合并（它们同为 record-N）。"""
    _mkdir("html", "record-4")
    _mkdir("allure", "record-4")

    got = sorted(os.path.basename(os.path.dirname(p)) for p in rl.existing_report_dirs([4]))
    assert got == ["allure", "html"], got


# ==================== 4. 真删 ====================


def test_remove_dirs_counts_only_what_it_actually_removed():
    """返回的是**真的删掉了**几个：路径不存在不算数（否则日志里的数字是虚的）。"""
    keep = _mkdir("html", "record-1")

    removed = rl.remove_dirs([keep, os.path.join(str(Path(keep).parent), "record-404")])

    assert removed == 1
    assert not os.path.exists(keep)


async def test_sweep_removes_orphans_in_every_family(db):
    """端到端：活着的留着、无主的删掉、按族返回计数。

    三族的"活着"必须各自造出来：执行记录 id=1 保不住 ``perf/result-1``，
    压测结果 id=1 也保不住 ``html/record-1``（见 `test_perf_and_record_ids_do_not_cross_contaminate`）。
    """
    db.add(ExecutionRecord(project_id=1, name="活着", target_id=1))
    plan = PerfPlan(project_id=1, name="计划")
    db.add(plan)
    await db.flush()
    result = PerfResult(plan_id=plan.id)
    db.add(result)
    await db.flush()
    assert result.id == 1, "本用例假定首个压测结果拿到 id=1"

    _mkdir("html", "record-1")     # 活着 → 留
    _mkdir("allure", "record-1")   # 活着 → 留
    _mkdir("perf", "result-1")     # 活着 → 留
    _mkdir("html", "record-77")    # 无主 → 删
    _mkdir("allure", "record-77")  # 无主 → 删
    _mkdir("perf", "result-77")    # 无主 → 删

    counts = await rl.sweep_orphan_report_dirs(db)

    assert counts == {"html": 1, "allure": 1, "perf": 1}, counts
    for key, name in (("html", "record-1"), ("allure", "record-1"), ("perf", "result-1")):
        assert os.path.isdir(os.path.join(rl.report_root(key).abs_path, name)), "活着的被误删"
    for key, name in (("html", "record-77"), ("allure", "record-77"), ("perf", "result-77")):
        assert not os.path.exists(os.path.join(rl.report_root(key).abs_path, name)), "孤儿没删掉"


async def test_sweep_keeps_perf_dir_of_a_live_result(db):
    """活着的压测结果必须保住自己的报告目录（与上一条相反的一头）。"""
    plan = PerfPlan(project_id=1, name="计划")
    db.add(plan)
    await db.flush()
    result = PerfResult(plan_id=plan.id)
    db.add(result)
    await db.flush()

    _mkdir("perf", f"result-{result.id}")

    counts = await rl.sweep_orphan_report_dirs(db)

    assert counts["perf"] == 0
    assert os.path.isdir(
        os.path.join(rl.report_root("perf").abs_path, f"result-{result.id}")
    ), "活着的压测结果的报告目录被误删"


# ==================== 5. 与项目清理接线（§1.6 缺口 A）====================


async def test_project_disk_targets_include_perf_report_dirs(db):
    """删项目的影响清单里必须有压测报告目录。

    修之前 `_disk_targets` 只收 html + allure 两条路径，perf 那支**掉了**——
    删项目不会清它，预览也不会提它，用户完全看不到这笔磁盘账。
    """
    from app.services.project_purge import _disk_targets

    db.add(ExecutionRecord(project_id=1, name="记录", target_id=1))
    plan = PerfPlan(project_id=1, name="计划")
    db.add(plan)
    await db.flush()
    result = PerfResult(plan_id=plan.id)
    db.add(result)
    await db.flush()

    _mkdir("html", "record-1")
    _mkdir("allure", "record-1")
    _mkdir("perf", f"result-{result.id}")

    dirs, _shots = await _disk_targets(db, 1)
    names = {os.path.basename(d) for d in dirs}

    assert names == {"record-1", f"result-{result.id}"}, f"漏了报告目录：{names}"


async def test_project_impact_preview_counts_perf_dirs(db):
    """预览的数字与实际会删的目录对得上（弹窗上的数是用户做决定的依据）。"""
    from app.services.project_purge import _count_items

    plan = PerfPlan(project_id=1, name="计划")
    db.add(plan)
    await db.flush()
    result = PerfResult(plan_id=plan.id)
    db.add(result)
    await db.flush()
    _mkdir("perf", f"result-{result.id}")

    items = {i["key"]: i["count"] for i in await _count_items(db, 1)}

    assert items.get("report_dirs") == 1, items


async def test_project_purge_really_deletes_perf_report_dir(db):
    """真删项目：压测报告目录必须从盘上消失（不只是被数出来）。"""
    from app.services.project_purge import purge_project_data

    plan = PerfPlan(project_id=1, name="计划")
    db.add(plan)
    await db.flush()
    result = PerfResult(plan_id=plan.id)
    db.add(result)
    await db.flush()
    path = _mkdir("perf", f"result-{result.id}")

    await purge_project_data(db, 1)

    assert not os.path.exists(path), "删项目后压测报告目录还在，说明清理没接上"


# ==================== 6. 源码守卫 ====================


def test_roots_are_resolved_lazily_so_tests_cannot_touch_the_real_dirs():
    """根路径必须**在读的时候**才算 abspath。

    在 import 期固化的话，测试的 `chdir` 隔离就失效了——而本文件里有几条**真删**
    的用例，后果是删掉开发机上真实的报告目录。这条用例本身就是隔离是否生效的探针。
    """
    probe = os.path.join(rl.report_root("html").abs_path, "record-probe")
    assert os.path.abspath(os.getcwd()) in os.path.abspath(probe), (
        f"报告根没跟着 CWD 走，磁盘隔离已失效：{probe}"
    )
    assert not os.path.exists(probe)


def test_project_purge_does_not_hand_assemble_report_paths():
    """`project_purge` 不许自己拼 `record-N` 路径——那正是 §1.6 漏掉 perf 的成因。

    判据是源码里不再出现报告根的常量与 ``f"record-{...}"`` 拼接；要拿路径只能走
    `report_lifecycle`（它才知道有几支报告）。
    """
    src = (Path(__file__).resolve().parents[1] / "app/services/project_purge.py").read_text(
        encoding="utf-8"
    )

    assert "ALLURE_ROOT" not in src, "project_purge 又直接引用了 ALLURE_ROOT"
    assert 'f"record-' not in src, "project_purge 又在自己拼 record-N 路径"
    assert "existing_report_dirs" in src and "existing_perf_dirs" in src, (
        "project_purge 没走 report_lifecycle 的目录枚举"
    )


def test_maintenance_script_uses_the_shared_orphan_sweep():
    """存量维护脚本必须用共享的孤儿判定，不许再自己写一份目录扫描。

    脚本原先那份只扫 html 与 allure——存量里的 perf 孤儿因此一直没人清。
    """
    src = (Path(__file__).resolve().parents[1] / "scripts/purge_project_orphans.py").read_text(
        encoding="utf-8"
    )

    assert "orphan_report_dirs" in src, "维护脚本没接共享的孤儿判定"
    assert "def _orphan_report_dirs" not in src, "维护脚本里还留着本地的那份目录扫描"
    assert "PerfResult.id" in src, "维护脚本没查活着的压测结果 id，perf 孤儿判不出来"
