"""异步执行端点 `POST /execution/run-async` 与它背后的持久化队列（§1.3）。

**为什么要有这一份**：实时日志（SSE）在 2026-08-16 曾被判定「无效」并把前端订阅整段删掉，
真因不在 SSE 本身 —— 唯一的执行入口 `POST /execution/run` 是同步的，要等整场跑完才返回
`record_id`。等前端拿到 id 时活已经干完，连上 `/records/{id}/stream` 只能看到一帧 done。
异步端点先回 id 再开跑，那条流才真的有内容。

2026-09-13 之后"开跑"这一步改由持久化队列承担（`services/exec_queue`）：端点只负责
**入队**，认领与执行在常驻消费循环里。所以这一组钉三件事：

1. **参数不合法必须当场报错**，不能回一个 record_id 让用户去日志面板里等一个必然失败的结果。
2. **端点返回时执行还没开始**，但记录已经在库里、任务已经落库（`status=queued` + `plan_args`）
   —— 这是 SSE 能接上、且进程重启能恢复的前提。
3. **任务炸了也必须发 done 帧**。这是 SSE 不会永远挂着的唯一防线：发 done 的地方在
   `finalize`，跑不到那里总线就永远收不到终止帧，前端面板一直转圈。

队列自身的语义（认领顺序、退避、启动恢复、只重试基础设施失败）在
`test_execution_queue.py` 里单独钉；这里只管路由层这一层。
"""
from __future__ import annotations

import asyncio
import json

import pytest
import pytest_asyncio
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

import app.models  # noqa: F401  注册全部模型，否则建表时 FK 找不到目标表
from app.api.v1 import execution as ex
from app.config import settings
from app.core.exceptions import NotFoundError
from app.database import Base
from app.models.execution import ExecutionRecord
from app.models.project import Project
from app.models.testdesign import TestCase
from app.services import exec_queue, exec_stream


@pytest_asyncio.fixture
async def db(tmp_path, monkeypatch):
    """文件库而非 :memory:：后者在 aiosqlite 下走 StaticPool，事务隔离是假的。

    **必须同时改掉 `app.database.async_session_maker`**：队列消费（`exec_queue.run_job`）
    是自己开会话的（认领是短事务，不能横跨整场执行），那个会话来自模块级工厂，默认指向
    真正的 `DATABASE_URL`。不替换的话测试会写到开发库 `atp_dev.db` 上 —— 这不是假设，
    写这组测试时就真把开发库里 id=1 的执行记录从 passed 改成了 error。
    """
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'runasync.db'}")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)

    maker = async_sessionmaker(engine, expire_on_commit=False)
    monkeypatch.setattr("app.database.async_session_maker", maker)

    async with maker() as session:
        yield session
    await engine.dispose()


class _User:
    id = 1


async def _seed_case(db) -> tuple[int, int]:
    proj = Project(name="异步执行项目")
    db.add(proj)
    await db.flush()
    case = TestCase(project_id=proj.id, name="一条用例", case_type="api")
    db.add(case)
    await db.commit()
    return proj.id, case.id


async def test_rejects_an_empty_selection_instead_of_returning_a_record_id(db):
    """没有可执行的用例 → 当场 4xx。

    回 record_id 再让后台失败的坏处是：用户会盯着日志面板等，而失败原因（选中的用例
    不存在）本该在按下按钮的那一刻就说清楚。
    """
    with pytest.raises(NotFoundError):
        await ex.run_tests_async(ex.RunRequest(case_ids=[]), _User(), db)


async def test_the_endpoint_returns_before_anything_runs(db, monkeypatch):
    """端点返回时执行还没开始跑，但任务已经落库、id 已经能用。

    这正是 SSE 能接上的前提，所以这条断言的是**时序**而不是结果。另外断言任务被完整
    落库（`plan_args`/`workers`/`run_user_id`）：没有这些，进程重启后只剩一行记录、
    重建不出计划，只能把它判死 —— 那正是 §1.3 要根治的。
    """
    _, case_id = await _seed_case(db)

    started = asyncio.Event()
    release = asyncio.Event()

    async def fake_run_execution(*_a, **_kw):
        started.set()
        await release.wait()  # 卡住不返回，模拟"活还在干"
        return {}

    monkeypatch.setattr(exec_queue, "run_execution", fake_run_execution)

    resp = await ex.run_tests_async(ex.RunRequest(case_ids=[case_id], workers=3), _User(), db)
    record_id = resp["data"]["record_id"]

    # 端点返回的是"已入队"，不是"已开跑"
    assert resp["data"]["status"] == "queued"
    assert record_id > 0
    assert resp["data"]["total"] >= 1
    assert not started.is_set(), "端点在返回前就把活干了，那 SSE 又接不上了"

    # 记录此刻已经可查 —— 前端就是靠这个 id 立即连流的
    await db.rollback()
    rec = await db.get(ExecutionRecord, record_id)
    assert rec is not None and rec.status == "queued"
    assert json.loads(rec.plan_args) == {
        "case_ids": [case_id],
        "suite_id": None,
        "env_id": None,
    }
    assert rec.workers == 3
    assert rec.run_user_id == _User.id

    # 消费循环做的事：认领 → 跑。端点早就返回了，活这时候才开始。
    assert await exec_queue.claim_next(db) == record_id
    task = asyncio.create_task(exec_queue.run_job(record_id))
    await asyncio.wait_for(started.wait(), timeout=5)
    release.set()
    await task
    exec_stream._buses.pop(record_id, None)


async def test_a_crashing_run_still_emits_done(db, monkeypatch):
    """执行炸了也必须发 done，否则前端日志面板永远转圈。

    同时把记录落成 error：面板关掉之后，用户回执行记录列表看到的也得是"错误"而不是
    一条永远 running 的僵尸记录。这里把重试上限设成 1，让第一次失败就是终态 ——
    重试路径本身由 `test_execution_queue.py` 覆盖。
    """
    monkeypatch.setattr(settings, "EXEC_QUEUE_MAX_ATTEMPTS", 1)
    _, case_id = await _seed_case(db)

    async def boom(*_a, **_kw):
        raise RuntimeError("驱动没起来")

    monkeypatch.setattr(exec_queue, "run_execution", boom)

    resp = await ex.run_tests_async(ex.RunRequest(case_ids=[case_id]), _User(), db)
    record_id = resp["data"]["record_id"]

    assert await exec_queue.claim_next(db) == record_id
    await exec_queue.run_job(record_id)

    bus = exec_stream.get_bus(record_id)
    assert bus.done, "执行异常后总线没有收到终止帧，SSE 会一直挂着"

    # _recent 是总线自己的近期事件缓存（SSE 迟连时靠它补看开头），直接读它
    # 比另起一个订阅者简单，也不用管订阅生命周期。
    frames = [f for f in bus._recent if '"event": "done"' in f]
    assert frames, "历史里找不到 done 帧"
    assert "error" in frames[-1]

    await db.rollback()
    rec = await db.get(ExecutionRecord, record_id)
    assert rec is not None and rec.status == "error", "记录还停在 running，列表里会留一条僵尸"
    assert "驱动没起来" in (rec.error or ""), "失败原因没有落点，详情页会显示成什么都没有"

    exec_stream._buses.pop(record_id, None)


async def test_the_sync_endpoint_is_left_alone(db, monkeypatch):
    """`POST /run` 必须保持同步语义：CI 触发与"等结果再展示"的调用方都依赖它。

    这条是防回归的 —— 把两个端点合并成一个"顺手改改"是很自然的冲动。
    """
    _, case_id = await _seed_case(db)

    calls: list[str] = []

    async def fake_run_execution(*_a, **_kw):
        calls.append("ran")
        return {"record_id": 1, "status": "passed", "results": []}

    monkeypatch.setattr(ex, "run_execution", fake_run_execution)

    resp = await ex.run_tests(ex.RunRequest(case_ids=[case_id]), _User(), db)

    # 返回时执行已经跑完（同步），而不是丢到队列里
    assert calls == ["ran"]
    assert resp["message"] == "执行完成"
