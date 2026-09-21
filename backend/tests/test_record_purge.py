"""删执行记录时的附属物清理：日志截图 / 站内通知 / 报告行 / 定时任务指针。

背景（真实故障）：SQLite 的 ``PRAGMA foreign_keys`` 在本项目里是关的（实测 0），
所以 ``test_reports.record_id`` 上的 ``ondelete="CASCADE"`` **一次都没触发过**。
用户库里的实况是 test_reports 2/2 全是孤儿、execution 类通知 16/20 是孤儿——
报告管理页列着一堆点开 404 的报告，铃铛里一串跳不过去的死链。

所以这组用例钉的是「清理必须在应用层显式做」，而不是「数据库会替我们做」。

与 test_report_delete_cleanup.py 的分工：那份钉磁盘上的报告目录（allure/html），
这份钉数据库行、截图文件与安全边界。
"""
from __future__ import annotations

import json

import pytest
import pytest_asyncio
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

import app.models  # noqa: F401  注册全部模型，否则建表时 FK 找不到目标表
from app.api.v1.execution import delete_record
from app.database import Base
from app.models.execution import ExecutionRecord, ScheduleTask, TestReport
from app.models.notification import CATEGORY_AI_CHAT, CATEGORY_EXECUTION, Notification
from app.models.system import User
from app.services.record_purge import count_orphans


@pytest_asyncio.fixture
async def db(tmp_path):
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'purge.db'}")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    async with async_sessionmaker(engine, expire_on_commit=False)() as session:
        yield session
    await engine.dispose()


@pytest.fixture(autouse=True)
def shots_dir(tmp_path, monkeypatch):
    """把截图根挪进 tmp：真删文件的用例绝不能碰 backend/uploads。"""
    from app.config import settings

    monkeypatch.setattr(settings, "UPLOAD_DIR", str(tmp_path / "uploads"))
    d = tmp_path / "uploads" / "ui-screenshots"
    d.mkdir(parents=True)
    return d


def _logs_with_shots(*paths: str) -> str:
    """造一份 record.logs：结构必须与 pytest_driver 落库的形状一致。"""
    return json.dumps(
        [
            {
                "case_id": 1,
                "name": "c",
                "steps": [
                    {
                        "name": "1. 点击",
                        "status": "failed",
                        "artifacts": [{"type": "screenshot", "path": p} for p in paths],
                    }
                ],
            }
        ],
        ensure_ascii=False,
    )


# ------------------------------------------------------------------ 整条删除
@pytest.mark.asyncio
async def test_delete_record_purges_everything(db, shots_dir):
    shot = shots_dir / "step-1.png"
    shot.write_bytes(b"\x89PNG")

    rec = ExecutionRecord(project_id=1, target_id=1, name="r", status="failed", logs=_logs_with_shots(str(shot)))
    other = ExecutionRecord(project_id=1, target_id=1, name="keep", status="passed", logs="[]")
    db.add_all([rec, other])
    await db.commit()

    user = User(username="u", email="u@x.com", hashed_password="x")
    db.add(user)
    await db.commit()

    db.add_all(
        [
            TestReport(record_id=rec.id, report_type="allure"),
            TestReport(record_id=other.id, report_type="allure"),
            Notification(
                user_id=user.id, category=CATEGORY_EXECUTION, level="failure",
                title="执行失败", source_id=rec.id,
            ),
            Notification(
                user_id=user.id, category=CATEGORY_EXECUTION, level="success",
                title="别的记录", source_id=other.id,
            ),
            # 同 source_id 但不同类别：AI 会话 id 与 record id 是两个命名空间，
            # 按 source_id 一把删会连带干掉别人的通知。
            Notification(
                user_id=user.id, category=CATEGORY_AI_CHAT, level="success",
                title="AI 会话", source_id=rec.id,
            ),
            ScheduleTask(
                project_id=1, name="定时", mode="daily", last_record_id=rec.id,
            ),
            ScheduleTask(
                project_id=1, name="别动我", mode="daily", last_record_id=other.id,
            ),
        ]
    )
    await db.commit()

    res = await delete_record(rec.id, None, db)
    await db.commit()
    purged = res["data"]["purged"]

    assert purged == {"screenshots": 1, "notifications": 1, "reports": 1, "schedules": 1}, purged
    assert not shot.exists(), "截图没删"

    assert await db.get(ExecutionRecord, rec.id) is None
    assert await db.get(ExecutionRecord, other.id) is not None, "删错了记录"

    reports = (await db.execute(select(TestReport.record_id))).scalars().all()
    assert reports == [other.id], reports

    kept = (await db.execute(select(Notification.category, Notification.source_id))).all()
    assert (CATEGORY_AI_CHAT, rec.id) in kept, "AI 会话通知被连带删了"
    assert (CATEGORY_EXECUTION, rec.id) not in kept, "执行通知没删"
    assert (CATEGORY_EXECUTION, other.id) in kept, "删了别的记录的通知"

    ptrs = dict((await db.execute(select(ScheduleTask.name, ScheduleTask.last_record_id))).all())
    assert ptrs["定时"] is None, "定时任务的悬挂指针没清"
    assert ptrs["别动我"] == other.id, "清错了别的任务的指针"


@pytest.mark.asyncio
async def test_missing_screenshot_file_is_not_an_error(db, shots_dir):
    """文件已经不在了也算达成目的，不该把删除搞失败。"""
    ghost = shots_dir / "gone.png"
    rec = ExecutionRecord(project_id=1, target_id=1, name="r", status="failed", logs=_logs_with_shots(str(ghost)))
    db.add(rec)
    await db.commit()

    res = await delete_record(rec.id, None, db)
    await db.commit()
    assert res["data"]["purged"]["screenshots"] == 0
    assert await db.get(ExecutionRecord, rec.id) is None


@pytest.mark.asyncio
async def test_orphan_counter_sees_the_backlog(db):
    """历史遗留的孤儿要能数出来，否则没法告诉用户"要不要清"。"""
    alive = ExecutionRecord(project_id=1, target_id=1, name="alive", status="passed", logs="[]")
    db.add(alive)
    await db.commit()

    user = User(username="u", email="u@x.com", hashed_password="x")
    db.add(user)
    await db.commit()

    db.add_all(
        [
            TestReport(record_id=alive.id, report_type="json"),
            TestReport(record_id=9999, report_type="json"),
            Notification(
                user_id=user.id, category=CATEGORY_EXECUTION, level="failure",
                title="死链", source_id=9999,
            ),
            ScheduleTask(project_id=1, name="悬挂", mode="daily", last_record_id=9999),
        ]
    )
    await db.commit()

    got = await count_orphans(db)
    assert got == {"reports": 1, "notifications": 1, "schedules": 1}, got


@pytest.mark.asyncio
async def test_deleting_a_missing_record_still_404s(db):
    from app.core.exceptions import NotFoundError

    with pytest.raises(NotFoundError):
        await delete_record(4242, None, db)
    assert (await db.execute(select(func.count(ExecutionRecord.id)))).scalar() == 0


# ---------------------------------------------------- 报告列表如实报告"记录还在不在"
@pytest.mark.asyncio
async def test_report_list_flags_orphans(db):
    """孤儿报告的 report_path 指向早被删掉的目录，点开必然 404。

    前端要靠这个标记决定还画不画「打开报告」，所以不能让它自己拿
    /execution/records 比对 —— 两张表的分页边界不同（报告可能多于记录、
    也可能少），拿一页去比另一页必然把"老但仍在"的记录判成已删。

    走 ASGITransport 的真 app（与 test_ai_usage_api 的 _app/_get 同模式）：
    依赖注入、分页解析、`response_model` 序列化都被真实执行，端点签名怎么改
    都由路由层接住；直接调端点函数的版本曾两次脆在**位置传参**上（实参错位
    到 `Depends` / `None` 上，报错看不出是参数顺序问题）。
    """
    from fastapi import FastAPI
    from httpx import ASGITransport, AsyncClient

    from app.api.v1 import reports as reports_api
    from app.api.v1.auth import get_current_user_dep
    from app.core.exceptions import register_exception_handlers
    from app.database import get_db

    alive = ExecutionRecord(project_id=1, target_id=1, name="alive", status="passed", logs="[]")
    db.add(alive)
    await db.commit()

    db.add_all(
        [
            TestReport(record_id=alive.id, report_type="xhtml", report_path="/html-reports/a"),
            TestReport(record_id=9999, report_type="xhtml", report_path="/html-reports/gone"),
        ]
    )
    await db.commit()

    app = FastAPI()
    register_exception_handlers(app)
    # 与 main.py 一致：reports.router 挂在 /api/v1/execution 前缀下。
    app.include_router(reports_api.router, prefix="/api/v1/execution")

    async def _override_db():
        yield db

    class _Superuser:
        is_superuser = True
        roles: list = []

    async def _override_user():
        return _Superuser()

    app.dependency_overrides[get_db] = _override_db
    app.dependency_overrides[get_current_user_dep] = _override_user

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        resp = await client.get(
            "/api/v1/execution/reports", params={"page": 1, "page_size": 50}
        )
    assert resp.status_code == 200, resp.text
    body = resp.json()
    # 经 `response_model` 序列化后是 dict，用下标访问。
    flags = {r["record_id"]: r["record_exists"] for r in body["items"]}
    assert flags == {alive.id: True, 9999: False}, flags
    assert body["total"] == 2


@pytest.mark.asyncio
async def test_purge_orphans_clears_the_backlog(db):
    """存量孤儿要能一次清干净，且不能碰仍有记录的那些行。"""
    from app.services.record_purge import purge_orphans

    alive = ExecutionRecord(project_id=1, target_id=1, name="alive", status="passed", logs="[]")
    db.add(alive)
    await db.commit()

    user = User(username="u", email="u@x.com", hashed_password="x")
    db.add(user)
    await db.commit()

    db.add_all(
        [
            TestReport(record_id=alive.id, report_type="json"),
            TestReport(record_id=9999, report_type="json"),
            Notification(
                user_id=user.id, category=CATEGORY_EXECUTION, level="success",
                title="活的", source_id=alive.id,
            ),
            Notification(
                user_id=user.id, category=CATEGORY_EXECUTION, level="failure",
                title="死链", source_id=9999,
            ),
            # AI 会话的 source_id 与 record id 无关，绝不能被当成孤儿清掉
            Notification(
                user_id=user.id, category=CATEGORY_AI_CHAT, level="success",
                title="AI", source_id=9999,
            ),
            # source_id 为空的通知（没有事件源）也不该被"不在存活集合里"误伤
            Notification(
                user_id=user.id, category=CATEGORY_EXECUTION, level="success",
                title="无源", source_id=None,
            ),
            ScheduleTask(project_id=1, name="悬挂", mode="daily", last_record_id=9999),
            ScheduleTask(project_id=1, name="正常", mode="daily", last_record_id=alive.id),
        ]
    )
    await db.commit()

    got = await purge_orphans(db)
    await db.commit()
    assert got == {"reports": 1, "notifications": 1, "schedules": 1}, got
    assert await count_orphans(db) == {"reports": 0, "notifications": 0, "schedules": 0}

    titles = set((await db.execute(select(Notification.title))).scalars().all())
    assert titles == {"活的", "AI", "无源"}, titles

    ptrs = dict((await db.execute(select(ScheduleTask.name, ScheduleTask.last_record_id))).all())
    assert ptrs == {"悬挂": None, "正常": alive.id}, ptrs
