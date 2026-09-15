"""异步执行的持久化队列（§1.3）。

**要解决的问题**：`POST /execution/run-async` 此前用 `asyncio.create_task` 把执行丢到
后台。那是**单进程内存态**：

  - 进程一重启，正在跑的任务连同"还没跑的任务"一起消失，记录永远停在 `running`——
    前端日志面板一直转圈、站内/站外通知永远不发；
  - 没有失败恢复：任务炸在半途（建计划失败、进程起不来、DB 瞬断）就只剩一条半死不活
    的记录，没人重试也没人改判；
  - 没有顺序保证：连点几次就是几场 pytest 同时开跑，互相抢 CPU 与浏览器。

**现在的形态**：队列就是 `execution_records` 表本身（见该模型 docstring 的论证）。
`status="queued"` 的行就是"待跑的任务"，`plan_args` 列存着重建计划所需的入参。进程内
常驻消费循环按 id 顺序认领 → 跑 → 推进到终态；进程重启由 :func:`recover_stuck` 把遗留
的 `running` 行重新排队或判死。

**为什么不是 Celery / RQ**：本平台默认零依赖（SQLite、`REDIS_URL` 默认空，见
`config.py` 的注释），后端是单进程 uvicorn。引入外部 broker 会把"装完依赖就能
`python -m app.main`"这条底线破掉。代价是多实例部署时每个进程都会起一份消费循环——
所以认领必须用**条件 UPDATE**（`WHERE id = ? AND status = 'queued'`，受影响行数为 0
说明别人抢到了），而不是"先读后写"。这与 `services/scheduler.py` 模块注释里预告的写法
是同一招，不是分布式锁。

**重试只覆盖基础设施失败**：:func:`requeue_or_fail` 的调用点在"这次执行没能正常收尾"
的 except 分支里，即建计划失败、进程异常、DB 错误这类。pytest 正常跑完、只是用例断言
挂了，走的是 `exec_engine.finalize` 的终态回写（`status=failed`），**不进这里**——断言
失败重跑一遍只会得到同样的红，还多烧一遍资源、多发一轮通知。
"""
from __future__ import annotations

import asyncio
import json
import logging
import time
from datetime import timedelta

from sqlalchemy import or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings
from app.core.logging import bind_trace, log_event, unbind_trace
from app.models.execution import ExecutionRecord
from app.models.mixins import utcnow
from app.services.exec_engine import build_plan, run_execution
from app.services.exec_stream import get_bus

logger = logging.getLogger(__name__)

# 认领时的竞争重试次数：多 worker（EXEC_QUEUE_WORKERS>1）下两个循环可能同时挑中同一条，
# 输的那个换一条再试，而不是空等一个轮询周期。
_CLAIM_RETRIES = 4


def queue_enabled() -> bool:
    """消费循环是否启用。关掉时端点走就地执行（见 `run_tests_async` 的退路分支）。"""
    return bool(getattr(settings, "EXEC_QUEUE_ENABLED", True))


def max_attempts() -> int:
    """重试上限，至少 1（= 不重试，只跑一次）。"""
    return max(1, int(getattr(settings, "EXEC_QUEUE_MAX_ATTEMPTS", 2)))


def _poll_seconds() -> float:
    # 下限 0.2s：配成 0 会让空队列时的循环变成忙等，把 CPU 打满
    return max(0.2, float(getattr(settings, "EXEC_QUEUE_POLL_SECONDS", 2.0)))


def _backoff_seconds(attempts: int) -> float:
    """第 ``attempts`` 次尝试失败后的退避秒数（attempts 从 1 起）。

    指数退避：BASE、2·BASE、4·BASE……避免基础设施刚坏就原地疯狂重试把日志刷满。
    """
    base = max(0.0, float(getattr(settings, "EXEC_QUEUE_BACKOFF_SECONDS", 10)))
    return base * (2 ** max(0, attempts - 1))


async def enqueue(
    db: AsyncSession,
    record: ExecutionRecord,
    *,
    plan_args: dict,
    workers: int,
    user_id: int | None,
) -> None:
    """把一条执行记录登记为待跑任务（不 commit，由调用方决定事务边界）。

    ``plan_args`` 存的是 `build_plan` 的入参原样。刻意不存 ExecPlan 本身：那里面挂着
    从请求会话查出来的 ORM 对象，会话一关就是过期实例，后台再读属性会抛
    DetachedInstanceError（`_run_in_background` 的老注释记着这个坑）。
    """
    record.status = "queued"
    record.plan_args = json.dumps(plan_args, ensure_ascii=False)
    record.workers = max(1, int(workers))
    record.run_user_id = user_id
    record.attempts = 0
    record.next_attempt_at = None
    record.error = None
    await db.flush()


async def claim_next(db: AsyncSession) -> int | None:
    """原子认领一条到期任务，返回 record_id；队列空则 None。

    两步（挑一条 → 条件 UPDATE）不是原子的，但条件 UPDATE 才是真正的闸门：`status`
    在 UPDATE 的 WHERE 里，只有受影响行数为 1 的那个循环算认领成功。输的那个换一条
    再试（最多 `_CLAIM_RETRIES` 轮）。

    ``attempts`` 在**认领时**就 +1，不是跑完才加：进程可能在跑的中途被杀，那种情况下
    没人有机会在收尾时累加，计数会永远停在 0，重试上限就形同虚设。
    """
    now = utcnow()
    for _ in range(_CLAIM_RETRIES):
        candidate = (
            await db.execute(
                select(ExecutionRecord.id)
                .where(
                    ExecutionRecord.status == "queued",
                    or_(
                        ExecutionRecord.next_attempt_at.is_(None),
                        ExecutionRecord.next_attempt_at <= now,
                    ),
                )
                .order_by(ExecutionRecord.id.asc())
                .limit(1)
            )
        ).scalar_one_or_none()
        if candidate is None:
            return None

        result = await db.execute(
            update(ExecutionRecord)
            .where(
                ExecutionRecord.id == candidate,
                ExecutionRecord.status == "queued",
            )
            .values(
                status="running",
                attempts=ExecutionRecord.attempts + 1,
                # 上一轮的失败原因先清掉：它已经被这次认领覆盖，留着会让详情页把
                # "上次为什么失败"和"这次正在跑"混在一屏里
                error=None,
            )
        )
        if result.rowcount == 1:
            await db.commit()
            return candidate
        # 竞争输了：别的 worker 抢先。回滚后重挑一条，别空等一个轮询周期。
        await db.rollback()
    return None


async def requeue_or_fail(db: AsyncSession, record_id: int, exc: BaseException) -> str:
    """一次**基础设施**失败：还有重试余量就重新排队，否则判 error。返回最终 status。

    刻意用 Core 语句读写而不是 ORM 实例：调用点刚做过 `rollback()`，会话里的实例已被
    过期，再读属性会触发一次隐式的同步刷新，在 async 会话里就是 MissingGreenlet。
    列级 SELECT 返回的是裸值，不碰身份映射，绕开这个坑。
    """
    message = f"{type(exc).__name__}: {exc}"[:2000]
    attempts = (
        await db.execute(
            select(ExecutionRecord.attempts).where(ExecutionRecord.id == record_id)
        )
    ).scalar_one_or_none()
    if attempts is None:
        # 记录被删了（用户在跑的过程中点了删除）：没有可回写的东西，当作终态处理
        await db.rollback()
        return "error"

    limit = max_attempts()
    if attempts < limit:
        delay = _backoff_seconds(attempts)
        await db.execute(
            update(ExecutionRecord)
            .where(ExecutionRecord.id == record_id)
            .values(
                status="queued",
                error=message,
                next_attempt_at=utcnow() + timedelta(seconds=delay),
            )
        )
        await db.commit()
        _emit_retry(record_id, attempt=attempts, delay=delay, error=message)
        return "queued"

    await db.execute(
        update(ExecutionRecord)
        .where(ExecutionRecord.id == record_id)
        .values(status="error", error=message, next_attempt_at=None)
    )
    await db.commit()
    return "error"


async def recover_stuck(db: AsyncSession) -> dict[str, int]:
    """启动恢复：把上个进程遗留的 `running` 任务重新排队或判死。

    **必须在消费循环启动之前调用**（`main.lifespan` 就是这么排的）：此刻本进程还没有
    任何任务在跑，所以不存在误伤正在执行的任务——与 `main._sweep_stuck_perf_runs`
    同一口径。

    `running` 行是"被认领后进程死了"：pytest 子进程随父进程退出而消失，重跑一遍是安全
    的。重试余量用尽的一律判 `error` 并写明原因，绝不留一条永远 `running` 的僵尸记录
    （那正是改动前 SSE 面板一直转圈的根因）。

    不碰 `queued` 行：它们本来就是等着跑的，新循环会按 `next_attempt_at` 自然捡起来。

    两条 UPDATE 的**顺序不能换**：第二条要判 `status == "running"`，而第一条已经把有余量
    的那些改成了 `queued`，所以第二条只会命中"余量用尽"的行。
    """
    requeued = await db.execute(
        update(ExecutionRecord)
        .where(
            ExecutionRecord.status == "running",
            ExecutionRecord.attempts < max_attempts(),
        )
        .values(
            status="queued",
            next_attempt_at=None,
            error="后端进程重启，上次执行中断，已自动重新排队",
        )
    )
    failed = await db.execute(
        update(ExecutionRecord)
        .where(ExecutionRecord.status == "running")
        .values(
            status="error",
            next_attempt_at=None,
            error="后端进程重启，上次执行中断，且已达最大重试次数",
        )
    )
    await db.commit()
    return {"requeued": requeued.rowcount or 0, "failed": failed.rowcount or 0}


def _emit_retry(record_id: int, *, attempt: int, delay: float, error: str) -> None:
    """把"这次失败了、正在退避重试"告诉已连上的 SSE 客户端。

    不发这一帧的话，客户端只看到日志停住——和"执行卡死"是同一个症状。
    """
    get_bus(record_id).publish(
        {
            "ts": time.time(),
            "event": "retry",
            "record_id": record_id,
            "attempt": attempt,
            "retry_in": delay,
            "error": error,
        }
    )


def _emit_terminal(record_id: int, *, status: str, error: str) -> None:
    """收尾帧。**这是 SSE 不会永远挂着的唯一防线**：正常路径的 done 帧由
    `exec_engine.finalize` 发，跑不到那里（建计划就炸了）就必须在这里补上，
    否则前端日志面板一直转圈。与改动前 `_run_in_background` 的 except 分支同职责。
    """
    get_bus(record_id).complete(
        {
            "ts": time.time(),
            "event": "done",
            "record_id": record_id,
            "status": status,
            "error": error,
        }
    )


async def run_job(record_id: int) -> None:
    """跑一条**已被认领**（status=running）的任务。异常一律不外抛——它跑在常驻循环里。

    自己开一个会话：认领那个会话是短事务，不能横跨整场 pytest 执行（长活会话在 MySQL
    上会被 wait_timeout 掐断，而且会让 SQLite 的写锁横跨几秒甚至几分钟）。
    """
    from app.database import async_session_maker

    # 执行链路追踪（§1.12a）：把整场执行绑到 `exec-<记录 id>` 这个 trace 上。
    # 用**记录 id 而不是随机值**是刻意的 —— 重试、进程重启后仍是同一个 trace，
    # 所以 `grep trace_id=exec-7` 一次就能把这条记录从认领到终态的全过程捞出来
    # （随机 id 只能覆盖"本次尝试"，恰恰丢掉最需要看的重试前后关系）。
    # 绑在这里而不是认领处：run_execution 及其下游（runner / 子进程 / 收尾）
    # 打的所有日志都自动带上它，不需要一层层传参。
    trace_token = bind_trace(f"exec-{record_id}")
    try:
        await _run_job_inner(record_id)
    finally:
        unbind_trace(trace_token)


async def _run_job_inner(record_id: int) -> None:
    from app.database import async_session_maker

    async with async_session_maker() as db:
        record = await db.get(ExecutionRecord, record_id)
        if record is None:
            # 认领之后、开跑之前被删了：没什么可做的，直接收工
            return
        log_event(logger, logging.INFO, "exec.job.start", record_id=record_id, name=record.name)
        try:
            plan_args = json.loads(record.plan_args or "{}")
            if not isinstance(plan_args, dict):
                plan_args = {}
            plan = await build_plan(db, **plan_args)
            await run_execution(
                db,
                plan=plan,
                name=record.name,
                triggered_by=record.triggered_by,
                record=record,
                workers=record.workers or 1,
                # 触发人从库里读回来（横跨进程重启后请求参数早没了），站内通知的归属
                # 靠它；None = 广播给所有启用账号，与 CI/定时触发同口径。
                user_id=record.run_user_id,
            )
            await db.commit()
        except Exception as exc:  # noqa: BLE001
            await db.rollback()
            status = await requeue_or_fail(db, record_id, exc)
            if status == "error":
                # 重试用尽：补一帧 done 收尾，否则总线永远等不到终止帧
                _emit_terminal(record_id, status="error", error=f"{type(exc).__name__}: {exc}")
            # 结构化事件取代了原来那句 `print("[warn] async execution ...")`（§1.12a）：
            # 事件名稳定、字段机器可读，可以直接写告警规则。原来那行走 stdout
            # （logs/backend.log），现在走结构化日志的 stderr（logs/backend.error.log）
            # —— 执行失败本来就该在那份文件里。
            log_event(
                logger,
                logging.WARNING,
                "exec.job.failed",
                record_id=record_id,
                attempt_result=status,
                error=type(exc).__name__,
                detail=str(exc),
            )


async def run_detached(record_id: int) -> None:
    """不经队列直接跑（`EXEC_QUEUE_ENABLED=False` 的退路，行为同改动前）。

    先自己把状态推到 `running` 并累加 attempts，再交给 `run_job`：这样"关掉队列"只是
    少了持久化与恢复，重试记账、SSE 收尾、错误落库这些行为与开队列时完全一致，不会
    变成两套语义。
    """
    from app.database import async_session_maker

    async with async_session_maker() as db:
        await db.execute(
            update(ExecutionRecord)
            .where(ExecutionRecord.id == record_id)
            .values(status="running", attempts=ExecutionRecord.attempts + 1, error=None)
        )
        await db.commit()
    await run_job(record_id)


async def worker_loop() -> None:
    """常驻消费循环。由 `app/main.py` 的 lifespan 启动，关停时 cancel。

    每轮开一个新会话：认领是短事务，长活会话在 MySQL 上会被 `wait_timeout` 掐断，
    而这个循环要活到进程结束（与 `scheduler_loop` 同一理由）。
    """
    from app.database import async_session_maker

    while True:
        claimed = False
        try:
            async with async_session_maker() as db:
                record_id = await claim_next(db)
            if record_id is not None:
                claimed = True
                await run_job(record_id)
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001
            # flush=True：stdout 重定向到文件/管道时是块缓冲，不 flush 运维看不到这行
            print(f"[warn] execution queue tick failed (non-fatal): {exc}", flush=True)

        # 刚跑完一条就立刻看下一条，别空等一个轮询周期：积压时能连着排空。
        if not claimed:
            await asyncio.sleep(_poll_seconds())


async def recover_on_startup() -> dict[str, int]:
    """`recover_stuck` 的会话包装：自己开会话，失败不阻断启动（照 `_sweep_*` 口径）。"""
    from app.database import async_session_maker

    try:
        async with async_session_maker() as db:
            counts = await recover_stuck(db)
    except Exception as exc:  # noqa: BLE001
        print(f"[warn] execution queue recovery failed (non-fatal): {exc}", flush=True)
        return {"requeued": 0, "failed": 0}
    if counts["requeued"] or counts["failed"]:
        print(
            f"[info] recovered stuck executions: requeued {counts['requeued']}, "
            f"failed {counts['failed']} (process restart)",
            flush=True,
        )
    return counts
