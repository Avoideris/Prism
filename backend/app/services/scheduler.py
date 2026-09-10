"""定时任务调度：随机时间触发 + 多浏览器串行展开。

平台此前只有「有人来敲」的两条执行入口（手动 `/execution/run`、CI Webhook `/ci/trigger`）。
本模块是第三条——进程内常驻的时间驱动入口，`triggered_by="schedule"`。

执行本体不在这里实现：与手动/CI 一样统一走 `app.services.exec_engine`。CI 模块曾经自带
一套简化执行逻辑，漏掉 UI 用例、前置条件、skipped 统计与 SSE 推送，那个坑不再踩第二遍。

为什么是 asyncio 循环而不是 APScheduler/Celery：后端是单进程 uvicorn（`app/main.py`
末尾的 `uvicorn.run(...)` 没有 `workers=N`），需求只到分钟粒度。代价写在这里——
一旦改成多 worker 或多实例，每个进程都会各跑一份循环、同一任务重复触发；届时的最小
改法是把占位换成带版本号的条件 UPDATE（`WHERE next_run_at = <读到的值>`，受影响行数
为 0 说明别人抢到了），而不是加分布式锁。

时区口径：`next_run_at` / `last_run_at` 一律 UTC（`UTCDateTime`）。`daily_time` 存的是
服务器本地墙上时间 "HH:mm"——页面填 02:00 就该在服务器凌晨两点跑。换算只在
:func:`compute_next_run` 里发生一次。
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

# 每项 = 一个复选框对应的一组执行参数。edge/chrome 走本机已装发行版（Playwright channel）
# 且有头；none 就是需求里的「不启动本地浏览器」——自带 chromium + 无头，也是本功能
# 出现之前平台唯一的行为。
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
        # 先落到本地墙上时间做日期运算，最后 astimezone 换回 UTC：直接在 aware 值上
        # replace(hour=...) 会保留旧的 UTC 偏移量，跨 DST 边界算错一小时。
        local_naive = now.astimezone().replace(tzinfo=None)
        base = local_naive.replace(hour=hh, minute=mm, second=0, microsecond=0)
        # 比的是基准时刻而非基准+新抖动：刚在 02:13 跑完（基准 02:00、抖动上限 30），
        # 拿 base+新抖动 去比会得出"今天 02:20 还没到"，于是同一天里放第二炮。
        if local_naive >= base:
            base += timedelta(days=1)
        jitter = randint(0, max(0, int(jitter_max_minutes)))
        return (base + timedelta(minutes=jitter)).astimezone(timezone.utc)

    lo = max(1, int(min_minutes))
    hi = max(lo, int(max_minutes))
    return now + timedelta(minutes=randint(lo, hi))


def expand_browsers(browsers: list[str], *, has_ui: bool) -> list[tuple[str, bool, str | None]]:
    """勾选 → 执行轮次 ``[(记录名后缀, headless, channel)]``。

    勾多个按顺序各跑一遍并给记录名加 ``[Edge]`` 之类后缀，否则执行记录里会出现几行
    名字一模一样、看不出是哪个浏览器的记录；只勾一个不加后缀（纯噪音）。

    目标里没有 UI 用例时无论勾几个都只跑一遍：接口用例根本不开浏览器，跑 N 遍只是把
    同一批请求打 N 次，再生成 N 条内容一致的记录和 N 份通知。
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

    串行而非并发：多浏览器是为了同一批 UI 用例在不同内核上各验一遍，并发起两个有头
    浏览器会互抢焦点，截图与 hover 类步骤会莫名失败。
    """
    if task.target_type == "perf":
        # 定时压测：目标线程组，等跑完拿终态。压测没有"浏览器"概念，
        # SLA 判定在引擎落库时已做（status 已含越线判 failed），这里只透传。
        from app.services import perf_runs

        out = await perf_runs.run_perf_group_sync(
            db, task.perf_group_id or 0, env_id=task.env_id, triggered_by="schedule"
        )
        return [out]

    kwargs = plan_kwargs(task)
    # 先建一份用来判断「目标里有没有 UI 用例」。第一轮复用它，后续轮次重建：
    # run_plan 会改写 plan.workers / plan.notes，复用同一对象会串味。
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
                # 刻意不传 user_id：定时触发没有"触发人"，站内通知因此广播给所有启用
                # 账号，否则夜里跑挂了站内一个人都看不见。与 CI Webhook 同一口径。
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

    多浏览器时状态取最差的那个：有一遍红就该报红，否则页面会因为最后一遍恰好绿了
    而把前面的失败盖掉。

    perf 目标 outs 只有单项，且没有 record_id 概念（结果是 perf_results.id，
    last_record_id 列名沿用但语义是"该次压测的 result_id"——页面上"打开上次记录"
    对 perf 行不生效，详情去性能页的压测历史看）。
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
            # 刚建/刚启用、或从老库升上来：先排一次，不立刻跑——立刻跑会让「保存配置」
            # 这个动作顺手在生产环境点了一炮。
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
            # 单个任务炸了不能带走整条循环：写进 last_error 让页面上说话，接着看下一个。
            task.last_status = "error"
            task.last_error = f"{type(exc).__name__}: {exc}"[:2000]
        # 下一次时刻在执行**结束后**才算：interval 的语义是「跑完之后隔一段随机时间」，
        # 执行前就算会让一次跑了两小时的任务在结束瞬间立刻再来一遍。
        task.next_run_at = next_run_for(task, now=utcnow())
        await db.commit()
    return ran


async def scheduler_loop() -> None:
    """常驻循环。由 `app/main.py` 的 lifespan 启动，关停时 cancel。

    每轮开一个新会话：长活会话在 MySQL 上会被 `wait_timeout` 掐断，而这个循环要活到
    进程结束。
    """
    from app.database import async_session_maker

    while True:
        try:
            async with async_session_maker() as db:
                await _tick(db)
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001
            # flush=True：stdout 重定向到文件/管道时是块缓冲，不 flush 运维看不到这行。
            print(f"[warn] schedule tick failed (non-fatal): {exc}", flush=True)
        await asyncio.sleep(POLL_SECONDS)
