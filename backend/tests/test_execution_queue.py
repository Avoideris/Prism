"""异步执行的持久化队列（§1.3）。

**为什么要有这一份**：改动前 `POST /execution/run-async` 用 `asyncio.create_task` 把执行
丢到后台——单进程内存态。进程一重启任务就没了，记录永远停在 `running`，前端日志面板
一直转圈、通知永远不发。这一组钉住"落库之后这些事不再发生"：

1. 入队必须把重建计划所需的一切写进库里（`plan_args` / `workers` / `run_user_id`），
   否则重启后只剩一行记录、重建不出计划，只能把它判死；
2. 认领必须是**原子的**（条件 UPDATE），否则多 worker 会重复跑同一条；
3. **只有基础设施失败才重试**——用例断言挂了重跑一遍只会得到同样的红；
4. 重启恢复不能留下永远 `running` 的僵尸记录。

这里刻意直连 `services/exec_queue` 的函数而不是走 HTTP：这组要断的是队列语义
（认领顺序、退避、恢复），路由层只是它的一个调用方，`test_run_async.py` 管那一层。
"""
from __future__ import annotations

import json
import logging

import pytest
import pytest_asyncio
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

import app.models  # noqa: F401  注册全部模型，否则建表时 FK 找不到目标表
from app.config import settings
from app.core.logging import StructuredFormatter, trace_id_var
from app.database import Base
from app.models.execution import ExecutionRecord
from app.models.project import Project
from app.models.testdesign import TestCase
from app.services import exec_queue, exec_stream
from app.services.exec_engine import build_plan, create_record


@pytest_asyncio.fixture
async def db(tmp_path, monkeypatch):
    """文件库而非 :memory:：后者在 aiosqlite 下走 StaticPool，事务隔离是假的。

    **必须同时改掉 `app.database.async_session_maker`**：`run_job` / `worker_loop` 都是
    自己开会话的（认领是短事务，不能横跨整场 pytest 执行），那个会话来自模块级工厂，
    默认指向真正的 `DATABASE_URL`。不替换的话测试会往开发库 `atp_dev.db` 上写。
    """
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'queue.db'}")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)

    maker = async_sessionmaker(engine, expire_on_commit=False)
    monkeypatch.setattr("app.database.async_session_maker", maker)

    async with maker() as session:
        yield session
    await engine.dispose()


@pytest_asyncio.fixture
async def case_id(db) -> int:
    proj = Project(name="队列项目")
    db.add(proj)
    await db.flush()
    case = TestCase(project_id=proj.id, name="一条用例", case_type="api")
    db.add(case)
    await db.commit()
    return case.id


async def _enqueue_one(db, case_id: int, **overrides) -> int:
    """建一条 queued 记录并入队，返回 record_id。"""
    plan_args = {"case_ids": [case_id], "suite_id": None, "env_id": None}
    plan = await build_plan(db, **plan_args)
    record = await create_record(
        db, plan, name="队列用例", triggered_by="manual", status="queued"
    )
    await exec_queue.enqueue(
        db,
        record,
        plan_args=plan_args,
        workers=overrides.get("workers", 1),
        user_id=overrides.get("user_id", 7),
    )
    await db.commit()
    return record.id


async def _reload(db, record_id: int) -> ExecutionRecord:
    """读一条记录的最新状态。

    `expire_all()` 不能省：`run_job` / `worker_loop` 都是**另开会话**写的，本会话的身份
    映射里那份实例还是入队时的旧值，而 `async_session_maker` 是 `expire_on_commit=False`
    —— 不显式过期就会读到入队那一刻的快照，测试会以一种极难归因的方式假绿。
    """
    await db.rollback()
    db.expire_all()
    record = await db.get(ExecutionRecord, record_id)
    assert record is not None
    return record


# ==================== 入队 ====================


async def test_enqueue_persists_everything_needed_to_rebuild_the_plan(db, case_id):
    """入队要把"重启后还能重建计划"所需的一切写进库，而不是只改个状态。"""
    record_id = await _enqueue_one(db, case_id, workers=4, user_id=7)
    record = await _reload(db, record_id)

    assert record.status == "queued"
    assert json.loads(record.plan_args) == {
        "case_ids": [case_id],
        "suite_id": None,
        "env_id": None,
    }
    assert record.workers == 4
    # 触发人必须落库：站内通知的归属靠它，异步执行横跨进程重启，请求参数早没了
    assert record.run_user_id == 7
    assert record.attempts == 0
    assert record.next_attempt_at is None  # 立即可领，不用等一个轮询周期
    assert record.error is None


# ==================== 认领 ====================


async def test_claim_returns_none_on_an_empty_queue(db):
    assert await exec_queue.claim_next(db) is None


async def test_claim_takes_the_oldest_and_marks_it_running(db, case_id):
    """先进先出：按 id 升序，且认领时就把状态推到 running、attempts 加一。

    attempts 必须在**认领时**加而不是跑完才加：进程可能死在跑的中途，那时没人有机会
    累加，计数会永远停在 0，重试上限就形同虚设。
    """
    first = await _enqueue_one(db, case_id)
    second = await _enqueue_one(db, case_id)

    claimed = await exec_queue.claim_next(db)
    assert claimed == first, "没有按 id 升序认领，队列会变成乱序"

    record = await _reload(db, first)
    assert record.status == "running"
    assert record.attempts == 1

    # 第二条还在队列里，下一次认领才轮到它
    assert await exec_queue.claim_next(db) == second


async def test_claim_skips_jobs_that_are_still_backing_off(db, case_id):
    """退避期内的任务不能被领走，否则退避等于没设。"""
    record_id = await _enqueue_one(db, case_id)
    record = await _reload(db, record_id)
    # 直接构造"还在退避中"的状态：等价于 requeue_or_fail 写过一次
    await exec_queue.claim_next(db)
    await exec_queue.requeue_or_fail(db, record_id, RuntimeError("连库瞬断"))

    assert await exec_queue.claim_next(db) is None, "退避期内的任务被提前领走了"

    # 把退避时间拨到过去，就又能领了
    from app.models.mixins import utcnow
    from sqlalchemy import update

    await db.execute(
        update(ExecutionRecord)
        .where(ExecutionRecord.id == record_id)
        .values(next_attempt_at=utcnow())
    )
    await db.commit()
    assert await exec_queue.claim_next(db) == record_id


async def test_only_queued_rows_are_claimable(db, case_id):
    """`pending`（老库遗留 / CI 同步路径建的）与终态一律不进队列。

    这是"改动不影响存量数据"的硬保证：老库里那些 `pending` 行如果被新循环认领并
    执行，重启一次就会凭空跑起来一批历史记录。
    """
    record_id = await _enqueue_one(db, case_id)
    record = await _reload(db, record_id)

    for legacy_status in ("pending", "passed", "failed", "error"):
        record.status = legacy_status
        await db.commit()
        assert await exec_queue.claim_next(db) is None, f"{legacy_status} 行被认领了"


# ==================== 重试：只覆盖基础设施失败 ====================


async def test_infra_failure_requeues_with_backoff_until_the_limit(db, case_id, monkeypatch):
    """基础设施失败要重排队 + 指数退避，用尽次数后才判 error。"""
    monkeypatch.setattr(settings, "EXEC_QUEUE_MAX_ATTEMPTS", 2)
    monkeypatch.setattr(settings, "EXEC_QUEUE_BACKOFF_SECONDS", 30)
    record_id = await _enqueue_one(db, case_id)

    # 第一次：认领 → 失败 → 回队列
    assert await exec_queue.claim_next(db) == record_id
    status = await exec_queue.requeue_or_fail(db, record_id, RuntimeError("驱动没起来"))
    assert status == "queued"
    record = await _reload(db, record_id)
    assert record.attempts == 1
    assert "驱动没起来" in (record.error or "")
    assert record.next_attempt_at is not None, "没有设退避时间，会原地疯狂重试"

    # 第二次：再认领（拨过退避）→ 再失败 → 次数用尽，判 error
    from datetime import timedelta

    from sqlalchemy import update

    from app.models.mixins import utcnow

    await db.execute(
        update(ExecutionRecord)
        .where(ExecutionRecord.id == record_id)
        .values(next_attempt_at=utcnow() - timedelta(seconds=1))
    )
    await db.commit()
    assert await exec_queue.claim_next(db) == record_id
    assert await exec_queue.requeue_or_fail(db, record_id, RuntimeError("还是不通")) == "error"

    record = await _reload(db, record_id)
    assert record.status == "error"
    assert record.attempts == 2
    assert record.next_attempt_at is None, "终态还留着退避时间，恢复清扫会把它当待跑任务"


async def test_run_job_requeues_on_infra_failure_and_keeps_the_sse_client_informed(
    db, case_id, monkeypatch
):
    """`run_job` 在基础设施失败时把任务放回队列，并发一帧 retry 告诉已连上的客户端。

    不发 retry 帧的话，客户端只看到日志停住——和"执行卡死"是同一个症状。
    """
    monkeypatch.setattr(settings, "EXEC_QUEUE_MAX_ATTEMPTS", 3)
    record_id = await _enqueue_one(db, case_id)
    assert await exec_queue.claim_next(db) == record_id

    async def boom(*_a, **_kw):
        raise RuntimeError("驱动没起来")

    monkeypatch.setattr(exec_queue, "run_execution", boom)
    await exec_queue.run_job(record_id)

    record = await _reload(db, record_id)
    assert record.status == "queued", "基础设施失败没有重排队"
    assert record.attempts == 1

    bus = exec_stream.get_bus(record_id)
    assert not bus.done, "只是重试，不该发终止帧（发了客户端就断了）"
    retries = [f for f in bus._recent if '"event": "retry"' in f]
    assert retries, "没有 retry 帧，客户端看到的是日志停住"
    assert "驱动没起来" in retries[-1]
    exec_stream._buses.pop(record_id, None)


async def test_run_job_gives_up_after_the_last_attempt_and_emits_done(
    db, case_id, monkeypatch
):
    """次数用尽 → 判 error 并补 done 帧。**这是 SSE 不会永远挂着的唯一防线**：
    正常路径的 done 由 `exec_engine.finalize` 发，而建计划就炸的情况根本跑不到那里。
    """
    monkeypatch.setattr(settings, "EXEC_QUEUE_MAX_ATTEMPTS", 1)
    record_id = await _enqueue_one(db, case_id)
    assert await exec_queue.claim_next(db) == record_id

    async def boom(*_a, **_kw):
        raise RuntimeError("建计划就炸了")

    monkeypatch.setattr(exec_queue, "run_execution", boom)
    await exec_queue.run_job(record_id)

    record = await _reload(db, record_id)
    assert record.status == "error"
    assert "建计划就炸了" in (record.error or "")

    bus = exec_stream.get_bus(record_id)
    assert bus.done, "重试用尽后没有发终止帧，前端日志面板会一直转圈"
    frames = [f for f in bus._recent if '"event": "done"' in f]
    assert frames and '"status": "error"' in frames[-1]
    exec_stream._buses.pop(record_id, None)


async def test_a_test_failure_is_not_retried(db, case_id, monkeypatch):
    """**用例断言挂了不重试**——重跑一遍只会得到同样的红，还多烧资源、多发通知。

    这里的假执行器模拟"pytest 正常跑完、只是有用例失败"：`finalize` 会把状态落成
    failed 就返回，不走异常分支。
    """
    monkeypatch.setattr(settings, "EXEC_QUEUE_MAX_ATTEMPTS", 3)
    record_id = await _enqueue_one(db, case_id)
    assert await exec_queue.claim_next(db) == record_id

    async def fake_run_execution(_db, *, record, **_kw):
        record.status = "failed"
        record.failed = 1
        await _db.commit()
        return {"record_id": record.id, "status": "failed"}

    monkeypatch.setattr(exec_queue, "run_execution", fake_run_execution)
    await exec_queue.run_job(record_id)

    record = await _reload(db, record_id)
    assert record.status == "failed", "断言失败被当成基础设施失败重跑了"
    assert record.attempts == 1, "attempts 被多加了，说明走了重试路径"
    assert record.error is None, "断言失败不该写进 error（那是基础设施失败的落点）"


# ==================== 启动恢复 ====================


async def test_recover_requeues_interrupted_runs_that_still_have_retries(db, case_id):
    """进程重启后遗留的 `running` 行要重新排队——pytest 子进程随父进程一起没了，
    重跑一遍是安全的。"""
    record_id = await _enqueue_one(db, case_id)
    await exec_queue.claim_next(db)  # → running，attempts=1

    counts = await exec_queue.recover_stuck(db)
    assert counts == {"requeued": 1, "failed": 0}

    record = await _reload(db, record_id)
    assert record.status == "queued"
    assert record.next_attempt_at is None, "恢复出来的任务应该立即可领，不该再等退避"
    assert "重启" in (record.error or "")


async def test_recover_fails_runs_whose_retries_are_exhausted(db, case_id, monkeypatch):
    """重试余量用尽的一律判 error 并写明原因——**绝不留永远 running 的僵尸记录**，
    那正是改动前 SSE 面板一直转圈的根因。"""
    monkeypatch.setattr(settings, "EXEC_QUEUE_MAX_ATTEMPTS", 1)
    record_id = await _enqueue_one(db, case_id)
    await exec_queue.claim_next(db)  # → running，attempts=1 = 上限

    counts = await exec_queue.recover_stuck(db)
    assert counts == {"requeued": 0, "failed": 1}

    record = await _reload(db, record_id)
    assert record.status == "error"
    assert "重启" in (record.error or "")


async def test_recover_leaves_queued_and_terminal_rows_alone(db, case_id):
    """恢复只动 `running`：`queued` 本来就等着跑，终态更不该被碰。"""
    waiting = await _enqueue_one(db, case_id)
    done = await _enqueue_one(db, case_id)
    record = await _reload(db, done)
    record.status = "passed"
    await db.commit()

    assert await exec_queue.recover_stuck(db) == {"requeued": 0, "failed": 0}

    assert (await _reload(db, waiting)).status == "queued"
    assert (await _reload(db, done)).status == "passed"


# ==================== 消费循环 ====================


async def test_worker_loop_drains_the_queue_and_then_waits(db, case_id, monkeypatch):
    """循环能自己把队列排空；空队列时它只是睡着，不该报错也不该忙等。

    轮询用的是**新会话**而不是本测试的 `db`：循环在别的会话里写，读同一会话只会看到
    入队那一刻的快照（`expire_on_commit=False`）。而 `ran.append` 放在收尾写库**之后**
    —— 放在前面的话，测试可能在假执行器写完之前就取消掉循环，记录会停在 running。
    """
    import asyncio

    from sqlalchemy import select, update

    from app.database import async_session_maker

    record_id = await _enqueue_one(db, case_id)
    ran: list[int] = []

    async def fake_run_job(rid: int) -> None:
        # 模拟执行收尾：把状态推到终态，否则循环会反复认领同一条
        async with async_session_maker() as s:
            await s.execute(
                update(ExecutionRecord)
                .where(ExecutionRecord.id == rid)
                .values(status="passed")
            )
            await s.commit()
        ran.append(rid)

    async def current_status(rid: int) -> str:
        async with async_session_maker() as s:
            return (
                await s.execute(select(ExecutionRecord.status).where(ExecutionRecord.id == rid))
            ).scalar_one()

    monkeypatch.setattr(exec_queue, "run_job", fake_run_job)
    monkeypatch.setattr(settings, "EXEC_QUEUE_POLL_SECONDS", 0.05)

    task = asyncio.create_task(exec_queue.worker_loop())
    try:
        for _ in range(200):
            await asyncio.sleep(0.02)
            if await current_status(record_id) == "passed":
                break
    finally:
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

    assert ran == [record_id], "循环没有恰好跑一次（0 次=没消费，多次=重复认领）"
    assert await current_status(record_id) == "passed"


async def test_run_detached_is_the_escape_hatch_when_the_queue_is_off(
    db, case_id, monkeypatch
):
    """`EXEC_QUEUE_ENABLED=False` 时端点走 `run_detached`：不经认领，但记账与收尾
    行为必须和走队列时一致，否则"关掉队列"就变成了另一套语义。"""
    record_id = await _enqueue_one(db, case_id)
    seen: dict[str, object] = {}

    async def fake_run_execution(_db, *, record, **_kw):
        seen["status_on_entry"] = record.status
        seen["attempts"] = record.attempts
        record.status = "passed"
        await _db.commit()
        return {}

    monkeypatch.setattr(exec_queue, "run_execution", fake_run_execution)
    await exec_queue.run_detached(record_id)

    assert seen["status_on_entry"] == "running", "就地执行前没把状态推到 running"
    assert seen["attempts"] == 1
    assert (await _reload(db, record_id)).status == "passed"


async def test_selecting_the_attempts_column_survives_a_rolled_back_session(db, case_id):
    """`requeue_or_fail` 用列级 SELECT 读 attempts 而不是读 ORM 实例。

    调用点刚 rollback 过，会话里的实例已被过期；读实例属性会触发一次隐式的同步刷新，
    在 async 会话里就是 MissingGreenlet。这条钉住那个写法不被"顺手改成 record.attempts"
    改回去。
    """
    record_id = await _enqueue_one(db, case_id)
    await exec_queue.claim_next(db)

    await db.rollback()  # 模拟调用点：异常分支先 rollback，再进 requeue_or_fail
    assert await exec_queue.requeue_or_fail(db, record_id, RuntimeError("x")) == "queued"

    attempts = (
        await db.execute(
            select(ExecutionRecord.attempts).where(ExecutionRecord.id == record_id)
        )
    ).scalar_one()
    assert attempts == 1


async def test_requeue_or_fail_on_a_deleted_record_is_a_noop(db):
    """执行中途用户点了删除：没有可回写的东西，不能抛异常把消费循环带走。"""
    await db.rollback()
    assert await exec_queue.requeue_or_fail(db, 999999, RuntimeError("x")) == "error"


class _CaptureLogs(logging.Handler):
    """在**记录产生的那一刻**就格式化，而不是事后拿 `LogRecord` 再 format。

    必须如此：`trace_id` 由 formatter 从 contextvar 读，而 contextvar 在 `run_job` 的
    `finally` 里已经复位了 —— 事后格式化只会得到空 trace_id。
    （同理，用 `caplog` 断言"上下文注入"会**假绿**：它存的正是未格式化的 record。）
    """

    def __init__(self) -> None:
        super().__init__()
        self.setFormatter(StructuredFormatter(fmt="logfmt"))
        self.lines: list[str] = []

    def emit(self, record: logging.LogRecord) -> None:  # noqa: D102
        self.lines.append(self.format(record))

    def line_for(self, event: str) -> str:
        for line in self.lines:
            if f"event={event}" in line:
                return line
        return ""


async def test_run_job_binds_the_execution_trace_to_its_logs(db, case_id, monkeypatch):
    """执行链路追踪（§1.12a）：整场执行绑到 `exec-<记录 id>` 这个 trace 上。

    用**记录 id 而不是随机值**是刻意的 —— 重试后仍是同一个 trace，运维拿到一条失败
    记录，`grep trace_id=exec-7` 就能把它从认领到终态的全过程捞出来；随机 id 只覆盖
    "本次尝试"，恰恰丢掉最需要看的重试前后关系。
    """
    monkeypatch.setattr(settings, "EXEC_QUEUE_MAX_ATTEMPTS", 3)
    record_id = await _enqueue_one(db, case_id)
    assert await exec_queue.claim_next(db) == record_id

    async def boom(*_a, **_kw):
        raise RuntimeError("驱动没起来")

    monkeypatch.setattr(exec_queue, "run_execution", boom)

    capture = _CaptureLogs()
    root = logging.getLogger()
    target = logging.getLogger("app.services.exec_queue")
    old_level = target.level
    root.addHandler(capture)
    target.setLevel(logging.INFO)  # 默认 root 是 WARNING，不放开就收不到 INFO 事件
    try:
        await exec_queue.run_job(record_id)
    finally:
        root.removeHandler(capture)
        target.setLevel(old_level)

    started = capture.line_for("exec.job.start")
    assert started, "没有 exec.job.start 事件，执行链路没绑 trace"
    assert f"trace_id=exec-{record_id}" in started
    assert f"record_id={record_id}" in started

    failed = capture.line_for("exec.job.failed")
    assert failed, "没有 exec.job.failed 事件"
    assert f"trace_id=exec-{record_id}" in failed
    assert "error=RuntimeError" in failed
    assert "attempt_result=queued" in failed

    # 必须复位：否则同一个消费循环 task 处理下一条记录时会串上一条的 trace
    assert trace_id_var.get() == ""
