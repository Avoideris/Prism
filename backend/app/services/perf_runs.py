"""性能压测的后台 run：把压测从 HTTP 请求的生命周期里剥出来。

**为什么需要**：原 `/perf/run` 是同步阻塞的——请求吊着等整场压测跑完，前端被迫把
axios 超时放宽到 duration×2+60 才不误报；时长一放开（PERF_MAX_DURATION_SEC 可配），
浏览器、反代的各类超时都会先到。现在 `POST /perf/run` 只负责「立案」（建结果行、
返回 result_id），真正的压测活在本进程的后台任务里；前端拿 result_id 连 SSE 流看
逐秒进度，随时可以叫停。

分工借鉴 `chat_runs.py`：**run（后台任务）负责跑**，客户端来不来都照跑；
**订阅者只是读帧缓冲**，断开只退订，绝不取消 run。帧缓冲里存的是原样 SSE 字符串，
「中途接进来」和「一开始就在听」逐字节相同（前端刷新页面重挂流就能补看全部曲线）。

帧协议（一帧一条 `data: {json}`）：
* ``{"type": "tick", "tick": {...}}`` —— 逐秒进度（TickAggregator 产物，与
  metrics.timeline 的桶同构，前端实时图与终态曲线无缝衔接）；
* ``{"type": "done", "metrics": {...}}`` —— 正常完成（含 CPU 采集结果）；
* ``{"type": "stopped", "metrics": {...}}`` —— 被用户停止（metrics 为部分数据）；
* ``{"type": "failed", "error": "..."}`` —— 执行失败。

**单进程边界（必须如实告知，不要在别处写成"永不中断"）**：注册表是本进程内存。
`uvicorn --reload` 重启、多 worker 部署的另一个 worker，都看不到这里的 run，重启
会真的中断在跑的压测（结果行停在 status=running，由 perf.stream 端点按 DB 状态
降级成单帧历史回放，不会让前端永远转圈）。跨重启续跑需要落库任务队列，不在本轮。
"""
from __future__ import annotations

import asyncio
import json
import threading
import time
from dataclasses import dataclass, field
from typing import Any, AsyncIterator

from starlette.concurrency import run_in_threadpool

from app.config import settings
from app.services import locust_runner, perf_distributed, perf_httpx
from app.services.perf_metrics import collect_cpu

# 终态 run 保留多久：够用户切回来看终态帧，又不至于长期占着内存（与 chat_runs 一致）
FINISHED_TTL_SECONDS = 600

# 订阅者干等多久发一次心跳（SSE 注释帧，反代不会把这条连接当死连接掐掉）
_HEARTBEAT_SECONDS = 15.0

_TERMINAL_TYPES = {"done", "stopped", "failed"}


def sse(obj: dict) -> str:
    """把 dict 包成一条 SSE data 帧（与 chat_runs.sse 同格式，各自独立小函数）。"""
    return f"data: {json.dumps(obj, ensure_ascii=False)}\n\n"


def _is_terminal(frame: str) -> bool:
    try:
        return json.loads(frame[5:].strip()).get("type") in _TERMINAL_TYPES
    except Exception:  # noqa: BLE001  心跳注释帧 / 坏帧都不是终态
        return False


@dataclass
class PerfRun:
    """一次压测的后台任务及其帧缓冲。"""

    result_id: int
    plan_id: int
    group_id: int
    # 展示与通知用的名字快照：线程组/计划之后被改名或删除，通知里仍该是发起时的名字
    plan_name: str = ""
    group_name: str = ""
    user_id: int | None = None
    metrics_url: str | None = None
    # SSH 采集通道快照（密码已解密——API 层解好传入；子进程/线程池不碰库）
    ssh: dict[str, Any] | None = None
    # 引擎参数（API 层在请求会话内组装好；后台任务里绝不复用请求会话查库）
    exec_targets: list[dict] = field(default_factory=list)
    exec_users: int = 1
    exec_duration: int = 1
    exec_spawn_rate: int = 1
    exec_rps: int | None = None
    exec_dataset_rows: list[dict[str, str]] = field(default_factory=list)
    # 项目全局变量：每个虚拟用户上下文的打底层（数据行同名键覆盖它）。
    # 接口级前置脚本靠它取 ${captcha_base} 这类项目变量。
    exec_base_vars: dict[str, str] = field(default_factory=dict)
    # 阶梯加压阶段表（非空 = 阶梯模式，总时长由段表决定）
    exec_stages: list[dict] = field(default_factory=list)
    # SLA 门限 {tps, p95_ms, error_rate}（可空项 = 不设该门槛），自然跑完时判定
    sla: dict[str, Any] = field(default_factory=dict)

    frames: list[str] = field(default_factory=list)
    # running → 正在压；done / failed / stopped → 终态
    status: str = "running"
    started_at: float = field(default_factory=time.monotonic)
    finished_at: float | None = None
    task: asyncio.Task | None = None
    # start_run 里绑定：tick 回调来自引擎工作线程，帧必须经由它回到事件循环线程
    loop: asyncio.AbstractEventLoop | None = None
    # 引擎侧轮询的停止旗标（Event 要传进工作线程/子进程，必须跨线程可见）
    stop_requested: threading.Event = field(default_factory=threading.Event)
    _waiters: list[asyncio.Future] = field(default_factory=list)

    @property
    def live(self) -> bool:
        return self.status == "running"

    def append(self, frame: str) -> None:
        """线程安全地写入一帧并唤醒所有订阅者。

        引擎跑在 run_in_threadpool 的工作线程里，tick 回调来自那个线程；asyncio 的
        Future **不是**线程安全的，唤醒必须回到事件循环线程（call_soon_threadsafe）。
        chat_runs 不需要这一层（它的帧生成器就在循环线程里），这里必须。
        """
        loop = self.loop
        if loop is not None and loop.is_running():
            loop.call_soon_threadsafe(self._append_in_loop, frame)
        else:
            self._append_in_loop(frame)

    def _append_in_loop(self, frame: str) -> None:
        self.frames.append(frame)
        self._wake()

    def _wake(self) -> None:
        for fut in self._waiters:
            # 已取消的 future 也是 done，set_result 会抛 InvalidStateError，必须先判
            if not fut.done():
                fut.set_result(None)
        self._waiters.clear()

    async def _wait_for_more(self) -> None:
        """等到有新帧或进入终态；超时则返回（由调用方发心跳后重试）。"""
        loop = asyncio.get_running_loop()
        fut: asyncio.Future = loop.create_future()
        self._waiters.append(fut)
        try:
            await asyncio.wait_for(fut, timeout=_HEARTBEAT_SECONDS)
        except asyncio.TimeoutError:
            pass
        finally:
            if fut in self._waiters:
                self._waiters.remove(fut)


_runs: dict[int, PerfRun] = {}


def prune(now: float | None = None) -> None:
    """清掉过期的终态 run（每次 start/subscribe 顺手做，不另起定时器）。"""
    current = time.monotonic() if now is None else now
    for rid, run in list(_runs.items()):
        if run.live or run.finished_at is None:
            continue
        if current - run.finished_at > FINISHED_TTL_SECONDS:
            _runs.pop(rid, None)


def get_run(result_id: int) -> PerfRun | None:
    """取一次压测的 run（含 TTL 内刚结束的，便于刷新页面补看终态帧）。"""
    prune()
    return _runs.get(result_id)


def live_run(result_id: int) -> PerfRun | None:
    run = get_run(result_id)
    return run if run is not None and run.live else None


def live_run_count() -> int:
    prune()
    return sum(1 for run in _runs.values() if run.live)


def start_run(result_id: int, **ctx: Any) -> PerfRun:
    """把一次压测挂成后台 run。ctx 见 PerfRun 字段——全部由 API 层在**请求会话内**
    组装成静态值：请求会话随响应关闭，后台任务里绝不复用它查库（需要库时自己开
    async_session_maker，与 execution._run_in_background 同纪律）。"""
    prune()
    run = PerfRun(result_id=result_id, **ctx)
    run.loop = asyncio.get_running_loop()
    _runs[result_id] = run
    run.task = asyncio.get_running_loop().create_task(_execute(run))
    return run


def _estimate_duration(run: PerfRun) -> float:
    """本次压测的预计时长：阶梯模式段表总长，简单模式 duration。"""
    if run.exec_stages:
        from app.services.perf_scenario import schedule_from, schedule_total

        return schedule_total(
            schedule_from(run.exec_stages, fallback_users=run.exec_users,
                          fallback_duration=run.exec_duration)
        )
    return float(run.exec_duration)


def _collect_cpu_ssh_safe(ssh: dict[str, Any]) -> float | None:
    from app.services.perf_metrics import collect_cpu_ssh

    return collect_cpu_ssh(
        host=ssh["host"], port=int(ssh.get("port") or 22),
        username=ssh.get("username") or "root",
        password=ssh.get("password"),
        client_keys=ssh.get("client_keys"),
    )


def _engine_timeout(run: PerfRun | None = None) -> float:
    """后台任务的兜底超时：locust 最坏路径 = 时长 + 65s 看门狗 + 15s 优雅宽限，
    再留一倍余量。保证哪怕引擎彻底僵死，SSE 订阅者也能拿到 failed 终帧，
    结果行不会永远停在 running。

    时长取**本次 run 的实际时长**（阶梯模式是段表总长；简单模式是 clamp 后的
    duration）——PERF_MAX_DURATION_SEC 默认 0=不限，全局值已不再是时长的真相。"""
    if run is not None:
        if run.exec_stages:
            from app.services.perf_scenario import schedule_from, schedule_total

            segs = schedule_from(
                run.exec_stages, fallback_users=run.exec_users,
                fallback_duration=run.exec_duration,
            )
            duration = schedule_total(segs)
        else:
            duration = float(run.exec_duration)
    else:
        duration = float(settings.PERF_MAX_DURATION_SEC or 0)
    return duration + 240.0


def _start_cpu_sampler(run: PerfRun, duration: float) -> tuple[threading.Thread, dict]:
    """SSH 周期采样的后台线程：与压测并行跑，逐点写进 box["timeline"]。

    采样时长 = 压测时长 + 尾差（引擎收尾和 CPU 拉取之间有间隙，多采几秒把曲线
    补完整）；间隔 2s——CPU 曲线的读者是人，秒级抖动没有信息量。
    """
    box: dict[str, Any] = {"timeline": [], "error": None}
    ssh = run.ssh or {}

    def _on_error(reason: str) -> None:
        # 只记最后一次失败原因（周期采样可能重试多次，最后一条最有诊断价值）
        box["error"] = reason

    def _on_sample(t_offset: float, cpu: float) -> None:
        point = {"sec": round(t_offset, 1), "cpu": cpu}
        box["timeline"].append(point)
        # 逐点实时推 SSE 帧：前端压测中就能看到 CPU 曲线长出来
        # （run.append 是线程安全的——call_soon_threadsafe 回事件循环，见 PerfRun.append）
        run.append(sse({"type": "cpu", "point": point}))

    def _sample_loop() -> None:
        from app.services.perf_metrics import collect_cpu_ssh

        collect_cpu_ssh(
            host=ssh["host"], port=int(ssh.get("port") or 22),
            username=ssh.get("username") or "root",
            password=ssh.get("password"),
            client_keys=ssh.get("client_keys"),
            duration=duration + 5.0, interval=2.0, on_sample=_on_sample,
            on_error=_on_error,
        )

    thread = threading.Thread(target=_sample_loop, daemon=True, name=f"cpu-sampler-{run.result_id}")
    thread.start()
    return thread, box


async def _execute(run: PerfRun) -> None:
    """后台执行一次压测并落库。异常也必须落终态 + 终帧：订阅者永远等得到收尾。"""
    # SSH 周期采样：压测开始即采样（与引擎并行），结束时 join 收曲线
    sampler_thread: threading.Thread | None = None
    sampler_box: dict[str, Any] | None = None
    if run.ssh and run.ssh.get("host"):
        est_duration = _estimate_duration(run)
        sampler_thread, sampler_box = _start_cpu_sampler(run, est_duration)
    try:
        metrics = await asyncio.wait_for(
            run_in_threadpool(_run_engine, run), timeout=_engine_timeout(run)
        )
        status = "stopped" if run.stop_requested.is_set() else "done"
        # 被测端 CPU：SSH 通道优先（压测期间已周期采样，曲线就在 sampler_box 里），
        # metrics_url 兜底（跑完后拉一次，旧口径）。两样都没配就如实标注。
        cpu_used = None
        cpu_source = "未配置采集端点"
        if sampler_thread is not None:
            # 等采样线程收尾（它最多再跑 5s 尾差）；join 放线程池不卡事件循环
            await run_in_threadpool(sampler_thread.join, 15.0)
            timeline = (sampler_box or {}).get("timeline") or []
            ssh_error = (sampler_box or {}).get("error")
            if timeline:
                metrics["cpu_timeline"] = timeline
                cpu_used = max(s["cpu"] for s in timeline)
                # 中途失败（采到几个点后断）：曲线照画，source 注明断点原因
                cpu_source = f"ssh（中途失败：{ssh_error}）" if ssh_error else "ssh"
            elif ssh_error:
                # 一个点都没采到：cpu_source 写**具体原因**（认证失败/连接超时...），
                # 而不是四个字让人猜
                cpu_source = f"ssh 不可达：{ssh_error}"
        if cpu_used is None and run.metrics_url:
            cpu_used = await run_in_threadpool(collect_cpu, run.metrics_url)
            cpu_source = "metrics_url"
        metrics["cpu_used"] = cpu_used
        metrics["cpu_source"] = cpu_source if cpu_used is not None else (
            "ssh 不可达" if run.ssh and run.ssh.get("host") else "未配置采集端点"
        )
        if run.stop_requested.is_set():
            metrics.setdefault("engine_note", "压测已被手动停止，指标为停止时刻的部分数据")
        if not run.stop_requested.is_set():
            # SLA 门限：只在自然跑完时判定（停止/失败的部分数据不算数，拿半截数据
            # 判 SLA 是冤枉被测系统）。任一越线 → 终态 failed，越线明细进
            # metrics.sla_violations（报告/通知/CI 退出码都读这一份）。
            violations = _sla_violations(run.sla, metrics)
            if violations:
                metrics["sla_violations"] = violations
                status = "failed"
        await _finalize(run, status=status, metrics=metrics, error="；".join(metrics.get("sla_violations", [])) or None)
    except asyncio.TimeoutError:
        await _finalize(
            run, status="failed", metrics=None,
            error=f"压测引擎超过 {_engine_timeout(run):.0f}s 未返回，已被强制收线",
        )
    except Exception as exc:  # noqa: BLE001
        await _finalize(
            run, status="failed", metrics=None,
            error=f"{type(exc).__name__}: {exc}",
        )


def _sla_violations(sla: dict[str, Any], metrics: dict[str, Any]) -> list[str]:
    """SLA 三门限判定：TPS 下限 / P95 上限 / 错误率上限。全空 = 无门槛。"""
    out: list[str] = []
    sla = sla or {}
    tps_floor = sla.get("tps")
    if tps_floor and metrics.get("tps", 0) < tps_floor:
        out.append(f"TPS {metrics.get('tps')} 低于门限 {tps_floor}")
    p95_ceil = sla.get("p95_ms")
    if p95_ceil and metrics.get("p95_ms", 0) > p95_ceil:
        out.append(f"P95 {metrics.get('p95_ms')}ms 超过门限 {p95_ceil}ms")
    err_ceil = sla.get("error_rate")
    if err_ceil is not None and float(metrics.get("error_rate", 0)) > float(err_ceil):
        out.append(f"错误率 {metrics.get('error_rate')}% 超过门限 {err_ceil}%")
    return out


def _run_engine(run: PerfRun) -> dict[str, Any]:
    """选引擎并真跑一轮（同步，放线程池）。降级链：distributed → local locust → httpx，
    降级必须留痕（engine_note），否则"为什么引擎换了"永远查不出来。"""
    def on_tick(tick: dict) -> None:
        run.append(sse({"type": "tick", "tick": tick}))

    metrics: dict[str, Any] | None = None
    engine_note: str | None = None
    if perf_distributed.distributed_available():
        try:
            metrics = perf_distributed.run_distributed(
                run.exec_targets, run.exec_users, run.exec_duration, run.exec_spawn_rate,
                on_tick=on_tick, stop_requested=run.stop_requested,
                rps=run.exec_rps, dataset_rows=run.exec_dataset_rows,
                stages=run.exec_stages or None, base_vars=run.exec_base_vars or None,
            )
        except Exception as exc:  # noqa: BLE001
            engine_note = f"分布式引擎不可用，已降级本地：{exc}"
        if metrics is None and perf_distributed.bind_probe_reason():
            # distributed_available 为 False 的情形（bind 预检失败）走不到上面 try，
            # 这里把预检原因补进 note
            engine_note = f"分布式引擎不可用，已降级本地：{perf_distributed.bind_probe_reason()}"
    if metrics is None and locust_runner.locust_available():
        try:
            metrics = locust_runner.run_with_locust(
                run.exec_targets, run.exec_users, run.exec_duration, run.exec_spawn_rate,
                on_tick=on_tick, stop_requested=run.stop_requested,
                rps=run.exec_rps, dataset_rows=run.exec_dataset_rows,
                stages=run.exec_stages or None, base_vars=run.exec_base_vars or None,
            )
        except Exception as exc:  # noqa: BLE001
            # 降级本身不该是静默的：否则"为什么引擎是 httpx"永远查不出来
            engine_note = engine_note or f"locust 不可用，已降级 httpx：{exc}"
    if metrics is None:
        metrics = perf_httpx._run_load(
            run.exec_targets, run.exec_users, run.exec_duration, run.exec_spawn_rate,
            on_tick=on_tick, stop_event=run.stop_requested,
            rps=run.exec_rps, dataset_rows=run.exec_dataset_rows,
            stages=run.exec_stages or None, base_vars=run.exec_base_vars or None,
        )
    if engine_note:
        metrics.setdefault("engine_note", engine_note)
    return metrics


async def _finalize(
    run: PerfRun, *, status: str, metrics: dict[str, Any] | None, error: str | None
) -> None:
    """把终态落库并推终帧。兜住一切异常：状态丢失可以容忍，订阅者挂着不能容忍。"""
    from app.database import async_session_maker
    from app.models.execution import PerfResult

    try:
        async with async_session_maker() as db:
            row = await db.get(PerfResult, run.result_id)
            if row is not None:
                row.status = status
                row.error = error
                if metrics is not None:
                    row.metrics = json.dumps(metrics, ensure_ascii=False)
                    # 反规范化副本仅供列表排序（Integer 截断），展示口径以 metrics JSON 为准
                    row.avg_rt_ms = int(metrics.get("avg_rt_ms", 0) or 0)
                    row.tps = int(metrics.get("tps", 0) or 0)
                    row.error_rate = float(metrics.get("error_rate", 0) or 0)
                await db.commit()
    except Exception as exc:  # noqa: BLE001
        print(f"[warn] perf run {run.result_id} finalize failed: {exc}", flush=True)

    run.status = status
    if status == "done":
        run.append(sse({"type": "done", "result_id": run.result_id, "metrics": metrics}))
    elif status == "stopped":
        run.append(sse({"type": "stopped", "result_id": run.result_id, "metrics": metrics}))
    elif metrics is not None:
        # SLA 越线：压测本身跑完了、数据是全的，只是没达标——帧里带上 metrics，
        # 前端能画完整曲线、_last_metrics 才捞得到（error 是越线明细）。
        run.append(sse({"type": "failed", "result_id": run.result_id,
                        "error": error, "metrics": metrics}))
    else:
        run.append(sse({"type": "failed", "result_id": run.result_id, "error": error}))
    run.finished_at = time.monotonic()
    run._wake()
    await _notify(run, status, metrics, error)


async def _notify(
    run: PerfRun, status: str, metrics: dict[str, Any] | None, error: str | None
) -> None:
    """压测是后台跑的，用户可能早就不在性能页了——终态推一条站内收件箱。
    push_notification 自己开事务、永不抛异常，不会把这里的收尾卷进回滚。"""
    from app.models.notification import CATEGORY_EXECUTION, LEVEL_FAILURE, LEVEL_SUCCESS
    from app.services.inbox import push_notification

    label = f"「{run.plan_name} / {run.group_name}」"
    try:
        if status == "done" and metrics:
            await push_notification(
                user_id=run.user_id,
                category=CATEGORY_EXECUTION,
                level=LEVEL_FAILURE if metrics.get("error_rate", 0) else LEVEL_SUCCESS,
                title=f"压测完成：{label}",
                body=(
                    f"TPS {metrics.get('tps', 0)} · 平均响应 {metrics.get('avg_rt_ms', 0)}ms · "
                    f"错误率 {metrics.get('error_rate', 0)}%（引擎 {metrics.get('engine', '—')}）"
                ),
                source_id=run.result_id,
            )
        elif status == "stopped":
            await push_notification(
                user_id=run.user_id,
                category=CATEGORY_EXECUTION,
                level=LEVEL_SUCCESS,
                title=f"压测已停止：{label}",
                body="结果为停止时刻的部分数据，已存入压测历史。",
                source_id=run.result_id,
            )
        else:
            await push_notification(
                user_id=run.user_id,
                category=CATEGORY_EXECUTION,
                level=LEVEL_FAILURE,
                title=f"压测失败：{label}",
                body=error,
                source_id=run.result_id,
            )
    except Exception as exc:  # noqa: BLE001  双保险：通知路径绝不能炸收尾流程
        print(f"[warn] perf run {run.result_id} notify failed: {exc}", flush=True)


async def subscribe(result_id: int, from_index: int = 0) -> AsyncIterator[str]:
    """订阅某次压测的帧流：先重放 `frames[from_index:]`，再跟随新帧直到终态。

    断开只退订，绝不取消 run（关页面/切菜单不影响在跑的压测）。
    """
    run = get_run(result_id)
    if run is None:
        # 明确回一帧"没在跑"：前端把"没有运行"和"运行中"分开，不靠超时猜
        yield sse({"type": "idle", "result_id": result_id})
        return

    index = max(0, from_index)
    while True:
        if index < len(run.frames):
            frame = run.frames[index]
            index += 1
            yield frame
            if _is_terminal(frame):
                return
            continue
        if not run.live:
            return
        await run._wait_for_more()
        if index >= len(run.frames) and run.live:
            yield ": keep-alive\n\n"


def stop(result_id: int) -> PerfRun | None:
    """请求停止：置旗标并立刻返回。引擎在下一个请求/下一轮循环检查旗标优雅收工，
    已采样本照常落库（status=stopped）。没有活跃 run 则 None。"""
    run = live_run(result_id)
    if run is None:
        return None
    run.stop_requested.set()
    return run


async def run_perf_group_sync(db, group_id: int, *, env_id: int | None = None,
                              triggered_by: str = "schedule") -> dict[str, Any]:
    """同步跑完一个线程组并返回终态信息（定时/CI 触发用）。

    与 POST /perf/run 的差异：那边是"立案即返回、前端订阅 SSE"；定时/CI 场景没有
    人在看实时流，需要的是**等结果落库再返回**（调度器要拿状态回写 last_status，
    CI 要拿状态当退出码）。所以这里自己建行、自己等 run.task 收尾，不走 SSE。
    仍受并发闸约束（live_run_count），调度与手动同排竞争同一份额度。
    """
    # 局部导入：api 层依赖 services，反向会循环
    from app.api.v1.perf import (
        _clamp_duration,
        _clamp_users,
        _ssh_snapshot,
        assemble_targets,
    )
    from app.models.execution import PerfPlan, PerfResult, PerfThreadGroup

    g = await db.get(PerfThreadGroup, group_id)
    if g is None:
        raise LookupError(f"线程组 {group_id} 不存在")
    plan = await db.get(PerfPlan, g.plan_id)
    if plan is None:
        raise LookupError(f"性能计划 {g.plan_id} 不存在")

    targets, dataset_rows, rps, base_vars = await assemble_targets(db, g, env_id)
    # clamp 走与手动 /perf/run 同一对函数：直写 min() 会把 PERF_MAX_* 的
    # 「0 = 不限制」约定读成上限 0（默认配置下 users 直接变 0）。
    users = _clamp_users(g.users)
    duration = _clamp_duration(g.duration_sec)
    spawn_rate = max(1, min(g.spawn_rate or 1, max(1, users)))

    result = PerfResult(
        plan_id=g.plan_id, group_id=g.id, status="running", metrics=None, error=None
    )
    db.add(result)
    await db.flush()
    await db.commit()

    run = start_run(
        result.id,
        plan_id=g.plan_id,
        group_id=g.id,
        plan_name=plan.name,
        group_name=g.name,
        user_id=None,  # 定时/CI 没有"触发人"：站内通知广播（与 run_execution 同口径）
        metrics_url=plan.metrics_url,
        ssh=_ssh_snapshot(plan),
        exec_targets=targets,
        exec_users=users,
        exec_duration=duration,
        exec_spawn_rate=spawn_rate,
        exec_rps=rps,
        exec_dataset_rows=dataset_rows,
        exec_base_vars=base_vars,
        # 阶梯段表也得跟着走：定时/CI 与手动触发压同一个线程组，
        # 漏了它就是「手动跑阶梯、定时跑扁平」的默默分叉。
        exec_stages=(json.loads(g.stages) if g.stages else []),
        sla={
            "tps": g.sla_tps,
            "p95_ms": g.sla_p95_ms,
            "error_rate": g.sla_error_rate,
        },
    )
    await run.task  # 等引擎收尾（终态已在 _finalize 落库）
    return {
        "result_id": result.id,
        "status": run.status,
        "metrics": _last_metrics(run),
        "group_name": g.name,
        "plan_name": plan.name,
        "triggered_by": triggered_by,
    }


def _last_metrics(run: PerfRun) -> dict[str, Any] | None:
    """从帧缓冲里捞终态帧的 metrics（_finalize 已把终帧 append 过）。

    done/stopped 帧必带 metrics；SLA 越线的 failed 帧也带（压测跑完了，数据是全的）；
    引擎崩掉的 failed 帧没有——如实返回 None。
    """
    for frame in reversed(run.frames):
        try:
            evt = json.loads(frame[5:].strip())
        except Exception:  # noqa: BLE001
            continue
        t = evt.get("type")
        if t in ("done", "stopped"):
            return evt.get("metrics")
        if t == "failed" and evt.get("metrics") is not None:
            return evt["metrics"]
        if t in ("failed", "idle"):
            return None
    return None


def reset_for_tests() -> None:
    """测试隔离用：清空注册表（生产代码不要调用）。"""
    for run in _runs.values():
        if run.task is not None and not run.task.done():
            run.task.cancel()
    _runs.clear()
