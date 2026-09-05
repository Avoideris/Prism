"""异步执行端点 `POST /execution/run-async` 与它的后台任务。

**为什么要有这一份**：实时日志（SSE）在 2026-08-16 曾被判定「无效」并把前端订阅整段删掉，
真因不在 SSE 本身 —— 唯一的执行入口 `POST /execution/run` 是同步的，要等整场跑完才返回
`record_id`。等前端拿到 id 时活已经干完，连上 `/records/{id}/stream` 只能看到一帧 done。
异步端点先回 id 再开跑，那条流才真的有内容。

这一组钉两件事：

1. **参数不合法必须当场报错**，不能回一个 record_id 让用户去日志面板里等一个必然失败的结果。
2. **后台任务抛异常时仍要发出 done 帧**。这是 SSE 不会永远挂着的唯一防线：发 done 的地方
   在 `finalize`，跑不到那里总线就永远收不到终止帧，前端面板一直转圈。
"""
from __future__ import annotations

import asyncio

import pytest
import pytest_asyncio
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

import app.models  # noqa: F401  注册全部模型，否则建表时 FK 找不到目标表
from app.api.v1 import execution as ex
from app.core.exceptions import NotFoundError
from app.database import Base
from app.models.execution import ExecutionRecord
from app.models.project import Project
from app.models.testdesign import TestCase
from app.services import exec_stream


@pytest_asyncio.fixture
async def db(tmp_path, monkeypatch):
    """文件库而非 :memory:：后者在 aiosqlite 下走 StaticPool，事务隔离是假的。

    **必须同时改掉 `app.database.async_session_maker`**：`_run_in_background` 是自己
    开会话的（请求会话随响应关闭），那个会话来自模块级工厂，默认指向真正的
    `DATABASE_URL`。不替换的话后台任务会写到开发库 `atp_dev.db` 上 —— 这不是假设，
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


async def test_returns_the_record_id_before_the_run_finishes(db, monkeypatch):
    """端点返回时执行还没开始跑，但 record 已经在库里、id 已经能用。

    这正是 SSE 能接上的前提，所以这条断言的是**时序**而不是结果。
    """
    _, case_id = await _seed_case(db)

    started = asyncio.Event()
    release = asyncio.Event()

    async def fake_run_execution(*_a, **_kw):
        started.set()
        await release.wait()  # 卡住不返回，模拟"活还在干"
        return {}

    monkeypatch.setattr(ex, "run_execution", fake_run_execution)

    resp = await ex.run_tests_async(ex.RunRequest(case_ids=[case_id]), _User(), db)
    record_id = resp["data"]["record_id"]

    assert resp["data"]["status"] == "running"
    assert record_id > 0
    assert resp["data"]["total"] >= 1

    # 记录此刻已经可查 —— 前端就是靠这个 id 立即连流的
    rec = await db.get(ExecutionRecord, record_id)
    assert rec is not None and rec.status == "running"

    # 后台任务确实跑起来了，而端点早已返回
    await asyncio.wait_for(started.wait(), timeout=5)
    release.set()
    await asyncio.sleep(0)  # 让后台任务收尾，避免 pending task 警告
    exec_stream._buses.pop(record_id, None)


async def test_a_crashing_background_run_still_emits_done(db, monkeypatch):
    """后台炸了也必须发 done，否则前端日志面板永远转圈。

    同时把记录落成 error：面板关掉之后，用户回执行记录列表看到的也得是"错误"而不是
    一条永远 running 的僵尸记录。
    """
    _, case_id = await _seed_case(db)

    async def boom(*_a, **_kw):
        raise RuntimeError("驱动没起来")

    monkeypatch.setattr(ex, "run_execution", boom)

    resp = await ex.run_tests_async(ex.RunRequest(case_ids=[case_id]), _User(), db)
    record_id = resp["data"]["record_id"]

    # 后台任务是 create_task 出去的，让出事件循环等它把异常处理完
    for _ in range(50):
        await asyncio.sleep(0.02)
        if exec_stream.get_bus(record_id).done:
            break

    bus = exec_stream.get_bus(record_id)
    assert bus.done, "后台异常后总线没有收到终止帧，SSE 会一直挂着"

    # _recent 是总线自己的近期事件缓存（SSE 迟连时靠它补看开头），直接读它
    # 比另起一个订阅者简单，也不用管订阅生命周期。
    frames = [f for f in bus._recent if '"event": "done"' in f]
    assert frames, "历史里找不到 done 帧"
    assert "error" in frames[-1]

    await db.rollback()
    rec = await db.get(ExecutionRecord, record_id)
    assert rec is not None and rec.status == "error", "记录还停在 running，列表里会留一条僵尸"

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

    # 返回时执行已经跑完（同步），而不是丢到后台
    assert calls == ["ran"]
    assert resp["message"] == "执行完成"
