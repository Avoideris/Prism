"""定时任务调度：随机时间触发 + 多浏览器串行展开。

进程内常驻的时间驱动执行入口，`triggered_by="schedule"`。执行本体不在这里实现，
与手动/CI 一样统一走 `app.services.exec_engine`。

用 asyncio 循环而非 APScheduler/Celery：后端是单进程 uvicorn、需求只到分钟粒度。
代价：改成多 worker/多实例后每进程各跑一份循环、同一任务重复触发；届时最小改法是把占位
换成带版本号的条件 UPDATE（`WHERE next_run_at = <读到的值>`），而非加分布式锁。

时区口径：`next_run_at` / `last_run_at` 一律 UTC；`daily_time` 存服务器本地墙钟 "HH:mm"，
换算只在 :func:`compute_next_run` 里发生一次。
"""
from __future__ import annotations

import asyncio
import json
import random
from datetime import datetime, timedelta, timezone
from typing import Any, Callable

from sqlalchemy import select

from app.models.execution import ScheduleTask
from app.models.mixins import utcnow
from app.services.exec_engine import build_plan, run_execution

MODES = ("interval", "daily")

# 每项 = 一组执行参数。edge/chrome 走本机已装发行版（有头）；none 是自带 chromium + 无头（历史默认）。
BROWSERS: dict[str, dict[str, Any]] = {
    "edge": {"label": "Edge", "channel": "msedge", "headless": False},
    "chrome": {"label": "Chrome", "channel": "chrome", "headless": False},
    "none": {"label": "无头", "channel": None, "headless": True},
}

# 醒来间隔。分钟粒度下 20 秒的误差看不出来，又不至于把空转查询压得太密。
POLL_SECONDS = 20


def parse_daily_time(value: str | None) -> tuple[int, int]:
    """解析 "HH:mm"。非法值回落 02:00 而不抛异常。

    调用点是调度循环：抛出去会让整条循环停在一个任务的脏数据上，连别的任务都不再触发。
    挡非法值是入口校验（`api/v1/schedules.py`）的事，这里只保证脏数据弄不挂调度器。
    """
    try:
        hh_s, mm_s = str(value or "").split(":", 1)
        hh, mm = int(hh_s), int(mm_s)
    except (ValueError, AttributeError):
        return 2, 0
    if not (0 <= hh <= 23 and 0 <= mm <= 59):
        return 2, 0
    return hh, mm


def parse_browsers(raw: str | None) -> list[str]:
    """JSON 文本 → 有序去重的选项列表。解析不出来回落 `["none"]`，理由同上。"""
    try:
        loaded = json.loads(raw or "")
    except (TypeError, ValueError):
        return ["none"]
    if not isinstance(loaded, list):
        return ["none"]
    picked = [b for b in dict.fromkeys(str(x) for x in loaded) if b in BROWSERS]
    return picked or ["none"]


def compute_next_run(
    *,
    mode: str,
    now: datetime,
    min_minutes: int = 30,
    max_minutes: int = 60,
    daily_time: str = "02:00",
    jitter_max_minutes: int = 30,
    randint: Callable[[int, int], int] = random.randint,
) -> datetime:
    """下一次触发时刻（UTC，带 tzinfo）。纯函数，`randint` 可注入以便断言。

    - ``interval``：``now + random(min, max)`` 分钟。语义是「每跑完一次隔一段随机时间再跑」，
      所以调用点必须在执行**结束后**调它。
    - ``daily``：次日（或今日尚未到点时的今日）``daily_time`` + ``random(0, jitter)`` 分钟。
    """
    if mode == "daily":
        hh, mm = parse_daily_time(daily_time)
        # 先落本地墙钟做日期运算再 astimezone 回 UTC：在 aware 值上 replace 会跨 DST 算错
        local_naive = now.astimezone().replace(tzinfo=None)
        base = local_naive.replace(hour=hh, minute=mm, second=0, microsecond=0)
        # 比基准时刻而非基准+新抖动：否则刚跑完可能同一天放第二炮
        if local_naive >= base:
            base += timedelta(days=1)
        jitter = randint(0, max(0, int(jitter_max_minutes)))
        return (base + timedelta(minutes=jitter)).astimezone(timezone.utc)

    lo = max(1, int(min_minutes))
    hi = max(lo, int(max_minutes))
    return now + timedelta(minutes=randint(lo, hi))


def expand_browsers(browsers: list[str], *, has_ui: bool) -> list[tuple[str, bool, str | None]]:
    """勾选 → 执行轮次 ``[(记录名后缀, headless, channel)]``。

    勾多个按顺序各跑一遍并给记录名加 [Edge] 等后缀（否则记录名一模一样）；只勾一个不加后缀。
    目标无 UI 用例时只跑一遍（接口用例不开浏览器，跑 N 遍只是重复打请求）。
    """
    picked = browsers or ["none"]
    if not has_ui or len(picked) == 1:
        first = BROWSERS[picked[0]]
        return [("", bool(first["headless"]), first["channel"])]
    return [
        (f" [{BROWSERS[k]['label']}]", bool(BROWSERS[k]["headless"]), BROWSERS[k]["channel"])
        for k in picked
    ]


# 目标类型。perf = 定时压测（目标线程组 task.perf_group_id）。
TARGET_TYPES = ("cases", "suite", "perf")


def plan_kwargs(task: ScheduleTask) -> dict[str, Any]:
    """执行目标 → `build_plan` 入参（与 CiTrigger 同一模型）。perf 目标不走这里。"""
    if task.target_type == "suite":
        return {"suite_id": task.suite_id, "env_id": task.env_id}
    try:
        ids = [int(x) for x in json.loads(task.case_ids or "[]")]
    except (TypeError, ValueError):
        ids = []
    return {"case_ids": ids, "env_id": task.env_id}


async def run_task_once(db, task: ScheduleTask) -> list[dict]:
    """跑一次（多浏览器则串行跑多遍），返回每遍的 `run_execution` 响应。

    串行而非并发：并发起两个有头浏览器会互抢焦点，截图/hover 类步骤会失败。
    """
    if task.target_type == "perf":
        # 定时压测：等跑完拿终态。SLA 判定在引擎落库时已做，这里只透传。
        from app.services import perf_runs

        out = await perf_runs.run_perf_group_sync(
            db, task.perf_group_id or 0, env_id=task.env_id, triggered_by="schedule"
        )
        return [out]

    kwargs = plan_kwargs(task)
    # 先建一份判断"目标里有没有 UI 用例"。首轮复用它、后续重建（run_plan 会改写 plan.workers/notes）。
    probe = await build_plan(db, **kwargs)
    has_ui = any((c.get("case_type") or "api") == "ui" for c in probe.cases)

    outs: list[dict] = []
    for index, (suffix, headless, channel) in enumerate(
        expand_browsers(parse_browsers(task.browsers), has_ui=has_ui)
    ):
        plan = probe if index == 0 else await build_plan(db, **kwargs)
        plan.headless = headless
        plan.browser_channel = channel
        outs.append(
            await run_execution(
                db,
                plan=plan,
                name=f"定时任务：{task.name}{suffix}",
                triggered_by="schedule",
                workers=task.workers,
                # 不传 user_id：定时触发没有"触发人"，站内通知广播给所有启用账号（同 CI）
            )
        )
    return outs


def next_run_for(task: ScheduleTask, *, now: datetime) -> datetime:
    """按任务自身配置算下一次时刻。:func:`compute_next_run` 的取参包装。"""
    return compute_next_run(
        mode=task.mode,
        now=now,
        min_minutes=task.min_minutes,
        max_minutes=task.max_minutes,
        daily_time=task.daily_time,
        jitter_max_minutes=task.jitter_max_minutes,
    )


def apply_outcome(task: ScheduleTask, outs: list[dict]) -> None:
    """把一次执行的结果落到任务的「上次」几列上。

    多浏览器时状态取最差的那个：一遍红就报红，否则最后一遍恰好绿会盖掉前面的失败。

    perf 目标 outs 只有单项，last_record_id 语义是该次压测的 result_id。
    """
    last = outs[-1] if outs else {}
    task.last_record_id = last.get("record_id") or last.get("result_id")
    task.last_status = (
        "failed" if any(o.get("status") == "failed" for o in outs) else last.get("status")
    )


async def _tick(db) -> int:
    """扫一轮到期任务并执行。返回本轮真正跑了几个。"""
    now = utcnow()
    rows = await db.execute(
        select(ScheduleTask).where(ScheduleTask.enabled == 1).order_by(ScheduleTask.id)
    )
    ran = 0
    for task in rows.scalars().all():
        if task.next_run_at is None:
            # 刚建/刚启用/老库升级：先排一次不立刻跑（立刻跑会让"保存配置"顺手点了一炮）
            task.next_run_at = next_run_for(task, now=now)
            await db.commit()
            continue
        if task.next_run_at > now:
            continue

        ran += 1
        task.last_run_at = now
        task.last_error = None
        await db.commit()
        try:
            apply_outcome(task, await run_task_once(db, task))
        except Exception as exc:  # noqa: BLE001
            # 单任务炸了不带走整条循环：写进 last_error 让页面说话，接着看下一个
            task.last_status = "error"
            task.last_error = f"{type(exc).__name__}: {exc}"[:2000]
        # 下一次时刻在执行结束后才算：否则跑了两小时的任务结束瞬间立刻再来一遍
        task.next_run_at = next_run_for(task, now=utcnow())
        await db.commit()
    return ran


async def scheduler_loop() -> None:
    """常驻循环。由 `app/main.py` 的 lifespan 启动，关停时 cancel。

    每轮开新会话：长活会话在 MySQL 上会被 wait_timeout 掐断
    """
    from app.database import async_session_maker

    while True:
        try:
            async with async_session_maker() as db:
                await _tick(db)
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001
            # flush=True：stdout 块缓冲时不 flush 运维看不到
            print(f"[warn] schedule tick failed (non-fatal): {exc}", flush=True)
        await asyncio.sleep(POLL_SECONDS)
