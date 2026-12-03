"""定时任务 API：校验与局部更新。

风格照 `test_ci_trigger.py`：直接 import 路由函数来调，自建内存库，不起 lifespan
（所以调度循环不会在测试里跑起来）。

锁住的点：

1. **启停开关只发 `{"enabled": false}`**——`ScheduleUpdate` 每个字段都必须可缺省，
   漏一个必填就是开关一路 422（CI 触发器那条路由踩过）。
2. **非法值必须在写入口挡住**：调度循环里的解析函数对脏数据一律回落而不抛，库里进了
   坏值不会报错、只会静默按默认值跑。
3. **改了调度参数要重排 `next_run_at`**：不重排的话「每 30~60 分钟」改成「每天 02:00」
   之后，旧口径算出的时刻还挂在半小时后。
4. **空目标要拒**：零用例的计划跑完还报 passed。
"""
from __future__ import annotations

import pytest
import pytest_asyncio
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from app.api.v1 import schedules as api
from app.core.exceptions import BadRequestError, NotFoundError
from app.database import Base
from app.models.execution import ScheduleTask


@pytest_asyncio.fixture
async def db():
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    maker = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)
    async with maker() as session:
        yield session
    await engine.dispose()


def _payload(**over):
    base = dict(project_id=1, name="每晚回归", target_type="cases", case_ids=[1, 2])
    base.update(over)
    return api.ScheduleIn(**base)


async def _create(db, **over):
    return (await api.create_schedule(_payload(**over), None, db))["data"]


# —— 创建 ——

@pytest.mark.asyncio
async def test_create_returns_a_scheduled_next_run(db):
    """建完立刻要有「下次执行」，否则页面上空着最长 20 秒，看着像没生效。"""
    got = await _create(db)
    assert got["next_run_at"] is not None
    assert got["enabled"] is True
    assert got["browsers"] == ["none"]  # 默认＝不启动本地浏览器
    assert got["case_ids"] == [1, 2]


@pytest.mark.asyncio
async def test_create_keeps_browser_order_and_dedupes(db):
    got = await _create(db, browsers=["chrome", "edge", "chrome"])
    assert got["browsers"] == ["chrome", "edge"]


@pytest.mark.asyncio
async def test_create_normalizes_daily_time(db):
    got = await _create(db, mode="daily", daily_time="2:5")
    assert got["daily_time"] == "02:05"


@pytest.mark.asyncio
@pytest.mark.parametrize("over,msg", [
    ({"name": "  "}, "名称"),
    ({"mode": "cron"}, "mode"),
    ({"target_type": "all"}, "target_type"),
    ({"case_ids": []}, "用例"),
    ({"target_type": "suite", "suite_id": None}, "套件"),
    ({"min_minutes": 0}, "至少"),
    ({"min_minutes": 60, "max_minutes": 30}, "不能小于"),
    ({"jitter_max_minutes": -1}, "不能为负"),
    ({"browsers": ["safari"]}, "浏览器"),
    ({"mode": "daily", "daily_time": "25:00"}, "HH:mm"),
    ({"mode": "daily", "daily_time": "boom"}, "HH:mm"),
])
async def test_create_rejects_bad_input(db, over, msg):
    with pytest.raises(BadRequestError) as exc:
        await _create(db, **over)
    assert msg in str(exc.value)


@pytest.mark.asyncio
async def test_create_accepts_a_suite_target(db):
    got = await _create(db, target_type="suite", suite_id=9, case_ids=[])
    assert (got["target_type"], got["suite_id"]) == ("suite", 9)


# —— 局部更新 ——

@pytest.mark.asyncio
async def test_toggle_only_sends_enabled(db):
    """核心回归：开关只发一个字段，不能 422。"""
    created = await _create(db)
    got = (await api.update_schedule(created["id"], api.ScheduleUpdate(enabled=False), None, db))["data"]
    assert got["enabled"] is False
    # 其余配置一个都不能被顺手改掉
    assert (got["name"], got["case_ids"], got["browsers"]) == (
        created["name"], created["case_ids"], created["browsers"]
    )


@pytest.mark.asyncio
async def test_switching_mode_reschedules_next_run(db):
    created = await _create(db, min_minutes=30, max_minutes=60)
    before = created["next_run_at"]
    got = (await api.update_schedule(
        created["id"], api.ScheduleUpdate(mode="daily", daily_time="02:00"), None, db
    ))["data"]
    assert got["next_run_at"] != before


@pytest.mark.asyncio
async def test_renaming_does_not_reschedule(db):
    """只改名不该动时间表——用户排好的时刻不能因为改个名就被推走。"""
    created = await _create(db)
    got = (await api.update_schedule(created["id"], api.ScheduleUpdate(name="新名"), None, db))["data"]
    assert got["next_run_at"] == created["next_run_at"]
    assert got["name"] == "新名"


@pytest.mark.asyncio
async def test_update_validates_the_merged_range(db):
    """只来一个值时也要用合并后的结果判：单独看 max=20 是合法的，合起来才是反向区间。"""
    created = await _create(db, min_minutes=30, max_minutes=60)
    with pytest.raises(BadRequestError):
        await api.update_schedule(created["id"], api.ScheduleUpdate(max_minutes=20), None, db)


@pytest.mark.asyncio
async def test_update_rejects_emptying_the_target(db):
    created = await _create(db)
    with pytest.raises(BadRequestError):
        await api.update_schedule(created["id"], api.ScheduleUpdate(case_ids=[]), None, db)


@pytest.mark.asyncio
async def test_update_missing_task_is_404(db):
    with pytest.raises(NotFoundError):
        await api.update_schedule(999, api.ScheduleUpdate(enabled=False), None, db)


# —— 列表 / 删除 ——

@pytest.mark.asyncio
async def test_list_filters_by_project(db):
    await _create(db, project_id=1, name="A")
    await _create(db, project_id=2, name="B")
    got = (await api.list_schedules(1, None, db))["data"]
    assert [t["name"] for t in got] == ["A"]


@pytest.mark.asyncio
async def test_delete_removes_the_task(db):
    created = await _create(db)
    await api.delete_schedule(created["id"], None, db)
    assert (await api.list_schedules(None, None, db))["data"] == []


@pytest.mark.asyncio
async def test_delete_missing_task_is_404(db):
    with pytest.raises(NotFoundError):
        await api.delete_schedule(999, None, db)


# —— 出参形状 ——

@pytest.mark.asyncio
async def test_dump_survives_broken_json_in_db(db):
    """库里的脏数据不能让列表页 500——出参解析失败要回落成空数组。"""
    t = ScheduleTask(project_id=1, name="脏", case_ids="not json", browsers="also not json")
    db.add(t)
    await db.flush()
    got = api._dump(t)
    assert got["case_ids"] == []
    assert got["browsers"] == ["none"]


@pytest.mark.asyncio
async def test_run_now_missing_task_is_404(db):
    with pytest.raises(NotFoundError):
        await api.run_schedule_now(999, None, db)


@pytest.mark.asyncio
async def test_run_now_does_not_move_the_schedule(db, monkeypatch):
    """「立刻跑一遍」是验配置，不该顺手把排好的时间表推走。"""
    created = await _create(db)

    async def fake_run(_db, _task):
        return [{"record_id": 7, "status": "passed"}]

    monkeypatch.setattr(api, "run_task_once", fake_run)
    got = (await api.run_schedule_now(created["id"], None, db))["data"]["task"]
    assert got["next_run_at"] == created["next_run_at"]
    assert (got["last_status"], got["last_record_id"]) == ("passed", 7)


@pytest.mark.asyncio
async def test_run_now_reports_failure_instead_of_swallowing_it(db, monkeypatch):
    created = await _create(db)
    await db.commit()  # 保留基线任务，模拟已存在的线上配置。

    async def boom(_db, _task):
        _task.name = "partial execution write"
        await _db.flush()
        raise RuntimeError("浏览器没装")

    monkeypatch.setattr(api, "run_task_once", boom)
    with pytest.raises(BadRequestError):
        await api.run_schedule_now(created["id"], None, db)
    await db.rollback()  # 模拟请求异常后的依赖回滚，再用新会话验证已提交的失败状态。
    async with async_sessionmaker(db.bind, class_=AsyncSession, expire_on_commit=False)() as check:
        t = await check.get(ScheduleTask, created["id"])
        assert t.last_status == "error"
        assert t.name == created["name"]
        assert t.next_run_at.isoformat() == created["next_run_at"]
        assert "浏览器没装" in t.last_error


# —— 编辑（页面上那支笔）——

@pytest.mark.asyncio
async def test_edit_saves_the_whole_form_at_once(db):
    """编辑弹窗一次提交整张表单，每个字段都要落库。

    页面把 FormState 整个发上来（不含 enabled），所以这里模拟的是真实载荷形状，
    而不是只改一两个字段。
    """
    created = await _create(db)
    got = (
        await api.update_schedule(
            created["id"],
            api.ScheduleUpdate(
                name="改过的名字",
                mode="daily",
                daily_time="23:30",
                jitter_max_minutes=5,
                target_type="cases",
                case_ids=[3],
                browsers=["edge", "chrome"],
                workers=4,
            ),
            None,
            db,
        )
    )["data"]
    assert got["name"] == "改过的名字"
    assert (got["mode"], got["daily_time"], got["jitter_max_minutes"]) == ("daily", "23:30", 5)
    assert got["case_ids"] == [3]
    assert got["browsers"] == ["edge", "chrome"], "勾选顺序即执行顺序，不能被排序"
    assert got["workers"] == 4


@pytest.mark.asyncio
async def test_edit_does_not_touch_the_enabled_switch(db):
    """表单里没有启停开关，保存不该顺手把停用的任务打开。"""
    created = await _create(db, enabled=False)
    assert created["enabled"] is False
    got = (await api.update_schedule(created["id"], api.ScheduleUpdate(name="仍然停用"), None, db))["data"]
    assert got["enabled"] is False


@pytest.mark.asyncio
async def test_edit_can_clear_the_environment(db):
    """把「执行环境」改回「默认环境」发的是 null，必须真的清掉。

    这里锁的是 `model_fields_set` 那段：用 `is not None` 判会把显式 null 当成
    「没传」而忽略，用户保存完发现环境根本没变——只有编辑功能才够得着这个坑。
    """
    created = await _create(db, env_id=9)
    assert created["env_id"] == 9
    got = (await api.update_schedule(created["id"], api.ScheduleUpdate(env_id=None), None, db))["data"]
    assert got["env_id"] is None, "显式 null 必须清空环境"


@pytest.mark.asyncio
async def test_partial_update_still_leaves_the_environment_alone(db):
    """行内启停开关只发 {"enabled": ...}，不在 fields_set 里，环境不能被顺带清掉。"""
    created = await _create(db, env_id=9)
    got = (await api.update_schedule(created["id"], api.ScheduleUpdate(enabled=False), None, db))["data"]
    assert got["env_id"] == 9
    assert got["enabled"] is False


@pytest.mark.asyncio
async def test_edit_rejects_an_empty_case_selection(db):
    """编辑时把用例全取消，必须挡住——否则任务跑完还报 passed。"""
    created = await _create(db)
    with pytest.raises(BadRequestError):
        await api.update_schedule(created["id"], api.ScheduleUpdate(case_ids=[]), None, db)


@pytest.mark.asyncio
async def test_edit_a_missing_task_is_not_found(db):
    with pytest.raises(NotFoundError):
        await api.update_schedule(9999, api.ScheduleUpdate(name="x"), None, db)
