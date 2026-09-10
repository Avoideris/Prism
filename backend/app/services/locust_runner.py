"""基于 Locust 的性能执行器：**父进程只探测、真跑在子进程**。

## 为什么必须是子进程（2026-08-23 真机取证）

`locust/__init__.py` 的第 15 行是 `gevent.monkey.patch_all()`——**import locust 就等于
给当前进程打 gevent 猴子补丁**。而进程里只要已经存在第二个线程（uvicorn 必然有：
anyio 线程池 + dev 模式的 watchfiles），patch_all 就死锁，实测栈：

    File "<frozen importlib._bootstrap>", line 365 in acquire
    File "<frozen importlib._bootstrap>", line 471 in _lock_unlock_module
    File "F:\\Prism\\venv\\Lib\\site-packages\\locust\\__init__.py", line 18 in <module>

旧实现把 `import locust` 放在 `locust_available()` 里、又在 async handler 里直接调，
于是点一次「开始压测」= **整个后端事件循环永久冻住**（取证：压测期间 GET /perf/plans
10 次全超时，90s 没有一次成功）。所以这里有两条硬规矩：

1. `locust_available()` 只用 `importlib.util.find_spec` 探，**绝不 import**（find_spec
   不执行模块体，因此不会触发 patch_all）。
2. 真跑走 `subprocess`：子进程是刚起的、只有主线程，patch_all 在那里是安全的
   （实测单线程进程里 locust 引擎正常出数：8974 回声服务 5s 内 2870 请求 / 533 TPS）。

顺带的好处：压测结束子进程退出，猴子补丁跟着一起消失，不会留在长命的后端进程里。

## 子进程协议

父 → 子：stdin 一段 JSON `{targets, users, duration_sec, spawn_rate, stop_file?}`，
写完即关——**子进程在 import locust 之前必须保持单线程**（见上：patch_all 遇到第二个
线程就死锁，所以不能预起"监视 stdin 的守护线程"，第一版就栽在这里）。
子 → 父：stdout 里两类前缀的行：

* `PRISM_PERF_TICK {json}` —— **逐秒进度帧**（SSE 实时图的数据源），每完整一秒一帧；
* `PRISM_PERF_JSON {json}` —— 终帧 metrics（locust 自己会往 stderr 打 CPU 告警之类的
  日志，靠前缀切开，不去猜"最后一行就是结果"）。

**提前停止（stop-file 协议）**：配置里带一个 `stop_file` 路径（临时目录下、每次运行
唯一的名字）。父进程要停止时**创建这个空文件**；子进程主循环每 0.2s 探一次存在性
（一个 stat 调用，阻塞微秒级，不碰 gevent 的任何机制），看到就 `runner.quit()` 优雅
收工——已采样本照常 summarize，分位/逐接口明细都还在。为什么不用 stdin 行协议、
不用本地 socket：前者要起线程（patch 死锁），后者在 Windows 上监听回环端口会撞
防火墙弹窗；一个标记文件是三选一里唯一不碰这些雷的。terminate 兜底留给"优雅不了"
的僵死子进程。

targets 每项 = `{method, url, headers, params, body_kind, body}`，与
`app.core.body.parse_body_payload` / `app.core.kv.parse_kv_map` 的输出口径一致，
由 `app.api.v1.perf` 组装。**用户变量不渲染**（性能场景没有用例上下文），但
**内置函数每请求渲染**（`render_target` → `${$uuid}` 等变真值，否则登录接口的
captcha/uuid 恒为同一字面量、全被验证码判失败）。
"""
from __future__ import annotations

import importlib.util
import json
import os
import statistics
import subprocess
import sys
import threading
import time
from typing import Any

from app.config import settings
from app.core.child_env import build_child_env
from app.runner.varsub import render_deep
from app.services import perf_scenario
from app.services.perf_scenario import (
    REQUEST_SAMPLES_CAP,
    UserContext,
    collect_error_samples,
    record_request_sample,
    effective_duration,
    response_dict,
    schedule_from,
    schedule_total,
    summarize_top_errors,
    users_at,
)

# 子进程回结果的行前缀：locust 的日志也走 stdout/stderr，不能靠"最后一行"猜
RESULT_PREFIX = "PRISM_PERF_JSON "
# 逐秒进度帧前缀（SSE 实时图数据源），结构见 TickAggregator.advance
TICK_PREFIX = "PRISM_PERF_TICK "


def render_target(t: dict, variables: dict[str, Any] | None = None, cache: dict[str, str] | None = None) -> dict:
    """每请求渲染一次占位符，返回渲染后的 target **副本**。

    渲染走 ``varsub.render_deep``：**用户变量先行**（``${token}`` 等，来自该虚拟用户的
    提取器产出/数据集行），**内置函数随后**（``${$uuid}`` 等）。``variables=None`` 时
    等价于旧的"只渲染内置函数"行为（现有调用/测试不受影响）。

    只渲染**内置函数与用户变量**、不碰不存在的名字：``${username}`` 这类原样留着
    （该由调用点报"名字没解析"，不在这层静默吞掉）；``${$uuid}`` 是纯动态值，不渲染
    就会让每个请求发同一个字面量——登录接口的 captcha / uuid 于是 100 个请求全一样，
    被验证码/参数校验判失败，压出来的是**错误路径**而不是登录性能。

    :param cache: 一次请求的内置函数求值作用域（§5.34）。调用方（UserContext.new_request）
        每请求给一份新 dict 并**同时**喂给请求渲染与断言求值——请求字段里的 ``${$uuid}``
        与断言期望值里的 ``${$uuid}`` 才是同一个值。不传则本函数自建（请求内多字段同值，
        断言另起一份——旧口径，仅历史调用路径在用）。
    每次一个**新 cache**：同一请求内 captcha 与 uuid 同值（关联字段要对得上，§5.34），
    请求之间各不相同。url / method 不渲染——url 每请求变会打散 locust 的按名统计，
    压测场景也基本不在 url 里放动态值。两条引擎（locust 子进程 / httpx 降级）都走这一处。
    """
    cache = cache if cache is not None else {}
    return {
        **t,
        "headers": render_deep(t.get("headers"), variables, cache),
        "params": render_deep(t.get("params"), variables, cache),
        "body": render_deep(t.get("body"), variables, cache),
    }


def locust_available() -> bool:
    """探测 locust 装了没——**只查 spec，不 import**。

    `import locust` 会 `gevent.monkey.patch_all()`，在多线程进程里死锁（见模块头）。
    `find_spec` 不执行模块体，因此可以在后端进程里安全调用。
    """
    try:
        return importlib.util.find_spec("locust") is not None
    except Exception:  # noqa: BLE001  找不到父包 / 路径异常都算"不可用"
        return False


class TickAggregator:
    """把带 ts 的样本流聚成**逐秒 tick 帧**——两条引擎（locust 子进程 / httpx 降级）共用。

    tick 与 summarize 的 timeline 同构（`{sec, rps, avg_rt_ms, errors, users}`，另带
    累计 total / error_rate 供指标卡实时刷新），所以前端实时图吃到 tick、终态吃到
    timeline，两段曲线可以无缝拼起来，不需要适配层。

    用法：引擎每轮循环（或专用线程）把**新增样本**喂给 `advance()`，它返回自上次调用
    以来所有**已完整**的秒桶（第 k 秒的桶要等墙钟过了 k+1 才发，宁可晚一秒不发半桶）。
    样本只追加不删除，游标推进只发生在调用线程里，与生产样本的线程之间靠
    list.append 的原子性 + GIL 隔离，不需要锁（与 _run_load 的 samples 同一套约定）。
    """

    def __init__(self, start_ts: float, spawn_rate: int, now_fn: Any = None,
                 stages: list[dict] | None = None, fallback_duration: int = 1,
                 users_measured: dict[int, int] | None = None):
        self._start_ts = start_ts
        self._spawn_rate = max(1, spawn_rate)
        # 引擎逐秒实测并发的**引用**（不拷贝）：引擎边跑边写，这里边读。
        # 第 k 秒的桶要等墙钟过了 k+1 才发，那时 users_measured[k] 已经采完整了。
        # 不传则退回推算，与旧行为逐字节一致。
        self._users_measured = users_measured
        # 阶梯模式：users 列按段表算（TickAggregator 的 users 字段是 timeline/实时
        # 图的并发曲线）；简单模式维持 (sec+1)*spawn_rate 公式。
        self._stages = stages or None
        self._fallback_duration = fallback_duration
        # now_fn 可注入：测试里给确定性的"现在"，边界（正好整秒）就不抖了
        self._now_fn = now_fn or time.time
        self._cursor = 0
        self._cnt: dict[int, int] = {}
        self._err: dict[int, int] = {}
        self._rt: dict[int, float] = {}
        self._cum_total = 0
        self._cum_errs = 0
        self._emitted = -1

    def _users_at(self, sec: int, peak_users: int) -> int:
        """第 sec 秒的在场并发：有实测值就用实测，否则阶梯按段表插值、简单按旧公式。

        实测优先不只是为了准，也是为了让**实时图与终态图同源**——两边口径不同时，
        用户会看到同一次压测的两张曲线在爬坡段对不上（实测 2026-09-10：199 秒里 39 处差 1，
        因为推算取的是那一秒**起点**的段表值，实测取的是那一秒**内的高水位**）。
        """
        if self._users_measured is not None and sec in self._users_measured:
            return int(self._users_measured[sec])
        if self._stages:
            from app.services.perf_scenario import schedule_from, users_at

            segs = schedule_from(self._stages, fallback_users=1,
                                 fallback_duration=self._fallback_duration)
            expected = users_at(segs, sec)
        else:
            expected = (sec + 1) * self._spawn_rate
        return min(peak_users, expected) if peak_users else 0

    def advance(self, samples: list[dict[str, Any]], peak_users: int) -> list[dict[str, Any]]:
        for s in samples[self._cursor:]:
            self._cursor += 1
            ts = s.get("ts")
            if ts is None:
                continue
            k = max(0, int(ts - self._start_ts))
            rt = s["rt"] or 0
            self._cum_total += 1
            self._cnt[k] = self._cnt.get(k, 0) + 1
            self._rt[k] = self._rt.get(k, 0.0) + rt
            if not s["ok"]:
                self._cum_errs += 1
                self._err[k] = self._err.get(k, 0) + 1
        now_sec = int(self._now_fn() - self._start_ts)
        out: list[dict[str, Any]] = []
        while self._emitted + 1 < now_sec:  # 桶 emitted+1 已经完整（墙钟过了它的下一秒起点）
            self._emitted += 1
            k = self._emitted
            n = self._cnt.get(k, 0)
            out.append(
                {
                    "sec": k,
                    "rps": n,
                    "avg_rt_ms": round(self._rt.get(k, 0.0) / n, 2) if n else 0,
                    "errors": self._err.get(k, 0),
                    # 在场并发：阶梯按段表插值，简单按加压节奏公式；夹到真起来的 peak_users
                    "users": self._users_at(k, peak_users),
                    "total": self._cum_total,
                    "error_rate": round(self._cum_errs / self._cum_total * 100, 2) if self._cum_total else 0,
                }
            )
        return out


def _metrics_from_ticks(
    ticks: list[dict[str, Any]], *, users: int, spawn_rate: int, duration_sec: int,
    engine: str, note: str,
) -> dict[str, Any]:
    """只有逐秒 tick、没有原始样本时的部分 metrics（子进程被停止/被杀）。

    分位、直方图、逐接口明细都要原始延迟样本，tick 里没有——如实给空，报告按既有的
    "诚实退化"跳过这些区块。误差刻意保守：avg_rt 用逐桶均值按请求数加权，与
    summarize 的总均值口径一致。
    """
    total = sum(t.get("rps", 0) for t in ticks)
    errors = sum(t.get("errors", 0) for t in ticks)
    elapsed = (ticks[-1]["sec"] + 1) if ticks else 0
    weighted_rt = sum(t.get("avg_rt_ms", 0) * t.get("rps", 0) for t in ticks)
    peak = max((t.get("users", 0) for t in ticks), default=0)
    ramp_sec = round(users / max(1, min(spawn_rate, users)), 2)
    return {
        "total": total,
        "tps": round(total / elapsed, 2) if elapsed else 0,
        "trans_per_sec": round(total / elapsed, 2) if elapsed else 0,
        "errors": errors,
        "error_rate": round(errors / total * 100, 2) if total else 0,
        "concurrency": peak,
        "configured_users": users,
        "spawn_rate": spawn_rate,
        "ramp_sec": ramp_sec,
        "ramp_incomplete": ramp_sec > duration_sec,
        "elapsed_sec": round(elapsed, 2),
        "cpu_used": None,
        "engine": engine,
        "engine_note": note,
        "partial": True,
        "avg_rt_ms": round(weighted_rt / total, 2) if total else 0,
        "p95_ms": 0,
        "min_ms": 0,
        "max_ms": 0,
        "percentiles": [],
        "latency_hist": [],
        "per_api": [],
        "timeline": [
            {k: t[k] for k in ("sec", "rps", "avg_rt_ms", "errors", "users")} for t in ticks
        ],
    }


def _stop_file_path() -> str:
    """停止标记文件的路径：临时目录下、进程内唯一（uuid），父进程创建、子进程轮询。"""
    import uuid

    import tempfile

    return os.path.join(tempfile.gettempdir(), f"prism-perf-stop-{uuid.uuid4().hex[:12]}")


def run_with_locust(
    targets: list[dict],
    users: int,
    duration_sec: int,
    spawn_rate: int = 1,
    on_tick: Any = None,
    stop_requested: threading.Event | None = None,
    rps: int | None = None,
    dataset_rows: list[dict[str, str]] | None = None,
    stages: list[dict] | None = None,
    base_vars: dict[str, str] | None = None,
) -> dict[str, Any]:
    """在**子进程**里用 locust 跑压测，返回与 httpx 降级引擎同结构的 metrics。

    :param targets: [{method, url, headers, params, body_kind, body, assertions?, extractors?}]
    :param users: 并发用户数
    :param duration_sec: 持续秒数
    :param spawn_rate: 每秒启动的用户数
    :param on_tick: 可选回调，每收到一帧逐秒 tick 调一次（SSE 实时图数据源）；
        回调抛异常只丢帧，不影响压测本身。
    :param stop_requested: 可选 threading.Event，置位后经 stop-file 通知子进程提前收工。
    :param rps: 目标吞吐量（均摊到每用户）；None 全速压。
    :param dataset_rows: 参数化数据行（API 层预解析，子进程连不了库），一个用户绑定一行。
    :raises RuntimeError: 子进程失败 / 超时 / 没吐出结果行——由调用方降级到 httpx。
        提前停止不算失败：有 tick 时合成部分 metrics 返回。
    """
    stop_file = _stop_file_path() if stop_requested is not None else None
    payload = json.dumps(
        {
            "targets": targets,
            "users": users,
            # 阶梯模式下传段表总长，master 子进程的到点退出与看门狗才有正确基准
            "duration_sec": effective_duration(stages, duration_sec),
            "spawn_rate": spawn_rate,
            **({"rps": rps} if rps else {}),
            **({"stages": stages} if stages else {}),
            **({"base_vars": base_vars} if base_vars else {}),
            **({"dataset_rows": dataset_rows} if dataset_rows else {}),
            **({"stop_file": stop_file} if stop_file else {}),
        },
        ensure_ascii=False,
    )
    try:
        # 子进程用 `python locust_runner.py` 起，sys.path[0] 是 app/services——够不到
        # `app.runner.builtins`（render_target 每请求渲染 ${$uuid} 要用它）。把 backend 根
        # 塞进 PYTHONPATH，子进程才 import 得到。backend 根 = 本文件上溯三级 services→app→backend。
        backend_root = os.path.dirname(
            os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        )
        # 压测脚本由用户配置渲染而来，且会 import app.runner.builtins：
        # 给它 PYTHONPATH，但不给 SECRET_KEY / DATABASE_URL。
        child_env = build_child_env(
            extra={
                "PYTHONPATH": backend_root + os.pathsep + os.environ.get("PYTHONPATH", ""),
            }
        )
        proc = subprocess.Popen(  # noqa: S603
            [sys.executable, "-X", "utf8", __file__],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            errors="replace",
            env=child_env,
        )
    except Exception as exc:
        raise RuntimeError(f"locust 子进程启动失败：{exc}") from exc

    stderr_tail: list[str] = []

    def _drain_stderr() -> None:
        # stderr 必须有人持续读：没人读时管道缓冲一满，子进程的下一条日志就会写阻塞。
        # 单独线程排空，只留尾巴做诊断（与旧 capture_output 的 tail 口径一致）。
        try:
            for ln in proc.stderr:
                stderr_tail.append(ln)
        except Exception:  # noqa: BLE001
            pass

    drain = threading.Thread(target=_drain_stderr, daemon=True)
    drain.start()

    result: dict[str, Any] | None = None
    ticks: list[dict[str, Any]] = []
    stop_sent = False
    grace_deadline: float | None = None
    # 兜底看门狗：readline 是阻塞的，子进程若卡死不出行，只有 kill 才能让它 EOF。
    # 余量比旧的 timeout=duration+60 略宽，把降级重跑的时间也留出来。
    # 看门狗按**有效时长**算（阶梯总长可以远超遗留 duration_sec 字段）
    watchdog = threading.Timer(effective_duration(stages, duration_sec) + 65, proc.kill)
    watchdog.daemon = True
    watchdog.start()
    try:
        assert proc.stdin is not None and proc.stdout is not None
        proc.stdin.write(payload)
        proc.stdin.close()  # 子进程 read() 到 EOF 就拿到完整配置；stop 走 stop-file（见模块头）
        while True:
            if (
                stop_requested is not None
                and stop_requested.is_set()
                and not stop_sent
                and stop_file is not None
            ):
                # 优雅停止：创建标记文件（子进程主循环轮询它），已采样本能出带分位的
                # 完整 metrics；宽限期内不出终帧再 terminate，用累计 tick 合成部分指标。
                stop_sent = True
                grace_deadline = time.monotonic() + 15
                try:
                    with open(stop_file, "w", encoding="utf-8") as f:
                        f.write("stop")
                except Exception:  # noqa: BLE001  写不出标记就只能等 watchdog 兜底
                    pass
            line = proc.stdout.readline()
            if not line:
                break  # EOF：子进程退出
            if line.startswith(RESULT_PREFIX):
                result = json.loads(line[len(RESULT_PREFIX):])
                break
            if line.startswith(TICK_PREFIX):
                try:
                    tick = json.loads(line[len(TICK_PREFIX):])
                except json.JSONDecodeError:
                    continue
                ticks.append(tick)
                if on_tick is not None:
                    try:
                        on_tick(tick)
                    except Exception:  # noqa: BLE001  回调坏了不能掀翻压测
                        pass
            if grace_deadline is not None and time.monotonic() > grace_deadline:
                proc.terminate()
                break
    finally:
        watchdog.cancel()
        try:
            if proc.stdin is not None:
                proc.stdin.close()
        except Exception:  # noqa: BLE001
            pass
        try:
            proc.wait(timeout=5)
        except Exception:  # noqa: BLE001
            proc.kill()
        if stop_file:
            try:
                os.unlink(stop_file)
            except OSError:
                pass
        # 等排空线程收尾，错误诊断的 tail 才不会因竞态而空白
        drain.join(timeout=1.0)

    if result is not None:
        return result

    if ticks:
        note = (
            "压测已被手动停止，仅有逐秒汇总（无分位/逐接口明细）"
            if stop_sent
            else "locust 子进程异常退出，仅有逐秒汇总（无分位/逐接口明细）"
        )
        return _metrics_from_ticks(
            ticks, users=users, spawn_rate=spawn_rate, duration_sec=duration_sec,
            engine="locust", note=note,
        )

    tail = ("".join(stderr_tail))[-600:]
    raise RuntimeError(f"locust 子进程没有返回指标（exit={proc.poll()}）：{tail}")


# ==================== 以下只在子进程里执行 ====================
def _request_kwargs(t: dict) -> dict[str, Any]:
    """把 target 里的 headers/params/body 翻成 requests（locust 用的是它）的关键字。

    httpx 的 `content=` 在 requests 里叫 `data=<bytes>`，这一层就是为了这个差异；
    body_kind 的取值口径见 `app.core.body`。
    """
    kw: dict[str, Any] = {}
    if t.get("headers"):
        kw["headers"] = t["headers"]
    if t.get("params"):
        kw["params"] = t["params"]
    kind, body = t.get("body_kind"), t.get("body")
    if kind == "json" and body is not None:
        kw["json"] = body
    elif kind == "data" and isinstance(body, dict):
        kw["data"] = body
    elif kind == "content" and isinstance(body, str) and body:
        kw["data"] = body.encode("utf-8")
    return kw


def _make_pre_pool(targets: list[dict], users: int) -> Any:
    """按需建前置 worker 池：没有 per_request 的 python 前置就返回 None。

    返回 None 时调用链上的 ``run_pre_python_pooled`` 会退回一次性子进程，
    所以 on_start 场景（绝大多数）不会白白多开几个常驻进程。

    池大小取 ``min(CPU 核数, 并发数)``：前置里的 OCR 是 CPU 密集型，开比核数
    多的 worker 只会互相抢 CPU；并发数比核数小时再多开也没人用。
    """
    need = any(
        (t.get("pre_mode") or "on_start") == "per_request"
        and (t.get("pre_script") or "").strip()
        and (t.get("pre_language") or "python").lower() == "python"
        for t in targets
    )
    if not need:
        return None
    from app.runner.precondition import PreconditionPool

    size = max(1, min(os.cpu_count() or 4, max(1, users)))
    _widen_gevent_threadpool(size)
    return PreconditionPool(size=size)


def _widen_gevent_threadpool(pool_size: int) -> None:
    """gevent 下把 hub 线程池撑到能容下前置 worker 的管道 I/O。

    Windows 上 gevent 没有异步管道：子进程的 ``stdin.flush`` / ``stdout.readline`` /
    stderr 排空全部派到 ``hub.threadpool`` 的真实线程上。而它默认 ``maxsize=10``，
    每个 worker 又要**长期**占 1 个槽（stderr 排空线程恒在阻塞读）、调用期间再占
    1 个（stdout.readline）——池一大就互相饵死。

    真机取证（本机 16 核、gevent 24.2.1）：池 4/8 全过且 0.3s 内返回；池 12 只回来 8 个、
    其余撑到 30s 看门狗；池 16 只回来 9 个。表现到上层就是“locust 子进程异常退出”：
    40s 的压测跑了 298s、零 tick，stderr 只留下 threadpool 里的 ``OSError: [Errno 22]``。

    不是 gevent 的 bug，是默认容量不适配本场景。调大安全：这些线程只阻塞在管道读写上，
    不持 GIL 也不跑 Python 代码；只撑大不调小，避免踩到 locust 自己已扩过的值。
    非 gevent 环境（perf_httpx 的线程模型、自动化路径）直接返回，不碰任何东西。
    """
    monkey = sys.modules.get("gevent.monkey")
    if monkey is None or not monkey.is_module_patched("subprocess"):
        return
    import gevent

    # 每 worker：stderr 常驻 1 + stdout 瞬时 1；再给 locust 自身和 stdin.flush 留 8 个富余。
    want = pool_size * 2 + 8
    tp = gevent.get_hub().threadpool
    if tp.maxsize < want:
        tp.maxsize = want


def build_api_user_class(
    targets: list[dict],
    dataset_rows: list[dict[str, str]] | None,
    users: int,
    rps: int | None = None,
    base_vars: dict[str, str] | None = None,
    pool: Any = None,
):
    """构建压测用的动态 HttpUser 类。**只允许在 locust 子进程里调**（会 monkey patch）。

    本地引擎与分布式 worker 共用这一个工厂：locust 分布式只按**类名**分发用户数量
    （dispatch.py 按 ``user_class.__name__`` 排序；worker 在自己的 Environment 里按名字
    解析类），不跨进程序列化类本身——所以 worker 用同一工厂在本地重建**同名**类即可，
    targets/数据行/断言/提取器全部随配置消息到达（见 perf_worker.py）。

    每请求：渲染（用户变量+内置函数，请求与断言共用 cache）→ 发请求 → 提取变量进
    本用户上下文 → 断言，失败即 ``r.failure()``。采样在 hit() 本体（samples 由调用方
    通过返回值注入的 list 承载；master 模式 worker 侧没有样本消费者，传 None 则不采）。
    """
    from locust import HttpUser, between, constant_throughput, task

    rows = dataset_rows or []
    samples: list[dict[str, Any]] = []
    requests: list[dict[str, Any]] = []
    contexts: list[UserContext] = []

    class ApiUser(HttpUser):
        # locust 要求给 host；每个 target 自带绝对 url，这里只是占位，请求走绝对地址
        host = targets[0]["url"] if targets else "http://localhost"
        # 默认全速（请求间零等待）；配置了目标 RPS 则在类创建后替换为 constant_throughput
        wait_time = between(0, 0)
        # ctx（UserContext）由 _ctx_init 在真实 __init__ 之后注入：数据行打底 + 提取产出

        @task
        def hit(self) -> None:
            # 轮转而不是按时间取模：按 time() 取模会让同一瞬间的所有用户都打同一个
            # target，多接口线程组的压力分布跟配置不符
            raw = targets[self._i % len(targets)]
            self._i += 1
            # per_request 前置：必须在 render_target **之前**跑——脚本刚产出的
            # captcha_code 这类变量要被本次请求的 ${var} 渲染到。失败只影响本次
            # 请求（不像 on_start 失败那样报销整个用户）：验证码偶尔识别不出是常态，
            # 让它计一次失败而不是搞死这个虚拟用户后续所有请求。
            per_req_err = self.ctx.run_precondition_for(raw, pool)
            # 每请求渲染：用户变量（数据行/提取产出）先行、内置函数随后；请求与断言
            # 共用同一份 cache——断言期望值里的 ${$uuid} 才跟请求里发出去的同值。
            cache: dict[str, str] = {}
            t = render_target(raw, self.ctx.variables, cache)
            name = f"{raw['method']} {raw['url']}"
            t0 = time.time()
            ok = False
            # 前置失败的用户：直接按失败采样，不真发请求（发了也全 4xx，只会污染指标）
            # 两类前置失败共用下面的“不真发请求，直接按失败采样”分支：
            # 本次请求的 per_request 失败优先（更具体），其次是整个用户的 on_start 失败。
            err: str | None = per_req_err or getattr(self, "_pre_error", None)
            assertion_rows: list[dict] = []
            status_code = None
            body: Any = ""
            if err is not None:
                duration_ms = 0
                samples.append({
                    "rt": 0, "ok": False, "ts": time.time(), "name": name, "err": err,
                })
                record_request_sample(
                    requests,
                    {
                        "ts": time.time(),
                        "name": name,
                        "method": t["method"],
                        "url": t["url"],
                        "req_headers": t.get("headers") or {},
                        "req_params": t.get("params") or {},
                        "req_body": perf_scenario.truncate_text(t.get("body"), 4000),
                        "status_code": None,
                        "resp_body": "",
                        "rt_ms": 0,
                        "ok": False,
                        "err": err,
                    },
                    cap=REQUEST_SAMPLES_CAP,
                )
                return
            try:
                with self.client.request(
                    t["method"],
                    t["url"],
                    name=name,
                    catch_response=True,
                    **_request_kwargs(t),
                ) as r:
                    duration_ms = int((time.time() - t0) * 1000)
                    # 连接层异常时 locust 给 status=0 的哑响应（不抛出，靠 .error 判断）
                    conn_err = getattr(r, "error", None)
                    if conn_err is not None:
                        err = f"连接失败: {conn_err}"
                    else:
                        status_code = r.status_code
                        try:
                            body = r.json()
                        except Exception:  # noqa: BLE001  非 JSON 原文进断言（contains/regex 用）
                            body = r.text or ""
                        resp = response_dict(
                            status_code=r.status_code, headers=r.headers,
                            cookies=r.cookies, body=body,
                        )
                        ok, err, assertion_rows = self.ctx.evaluate(
                            raw.get("assertions"), raw.get("extractors"), resp, duration_ms,
                            cache=cache,
                        )
                    if not ok:
                        # catch_response 的失败必须显式标记（不标记默认算成功）
                        r.failure(err or "未知失败")
            except Exception as exc:  # noqa: BLE001  读体炸了等引擎层意外也按失败采样
                duration_ms = int((time.time() - t0) * 1000)
                err = f"{type(exc).__name__}: {exc}"
            samples.append(
                {
                    "rt": duration_ms,
                    "ok": ok,
                    "ts": time.time(),
                    "name": name,
                    **({"err": err} if err else {}),
                    # 错误样本的报文细节（错误钻取）：只留失败请求的，节省内存
                    **({
                        "err_detail": {
                            "status_code": status_code,
                            "body": (body if isinstance(body, str)
                                     else json.dumps(body, ensure_ascii=False))[:20000],
                        }
                    } if not ok and err else {}),
                }
            )
            # 请求历史样本（View Results Tree 对标）：上限由调用方 config 控制，
            # 满了失败顶替成功（perf_scenario.record_request_sample）
            record_request_sample(
                requests,
                {
                    "ts": time.time(),
                    "name": name,
                    "method": t["method"],
                    "url": t["url"],
                    "req_headers": t.get("headers") or {},
                    "req_params": t.get("params") or {},
                    "req_body": perf_scenario.truncate_text(t.get("body"), 4000),
                    "status_code": status_code,
                    "resp_body": perf_scenario.truncate_text(body, 16000),
                    "rt_ms": duration_ms,
                    "ok": ok,
                    **({"err": err} if err else {}),
                    **({"assertions": assertion_rows} if assertion_rows else {}),
                },
                cap=REQUEST_SAMPLES_CAP,
            )

    if rps:
        per_user = max(rps, 1) / max(users, 1)
        ApiUser.wait_time = constant_throughput(per_user)

    # 每用户上下文：locust 顺序 spawn 用户，真实 __init__ 后按序领数据行（cycle 语义：
    # 行数 < 用户数时多用户共用一行——同一账号被多个用户模拟，语义可接受且可预期）
    _orig_init = ApiUser.__init__

    def _ctx_init(self, *a, **kw):
        _orig_init(self, *a, **kw)
        self._i = 0
        # 项目全局变量打底，数据行同名键覆盖（行是这个用户的专属身份，优先级更高）
        _row = rows[len(contexts) % len(rows)] if rows else None
        self.ctx = UserContext({**(base_vars or {}), **(_row or {})})
        contexts.append(self.ctx)
        # 接口级前置脚本：只跑 pre_mode=on_start 的（默认），每用户启动时一次。
        # 变量（如 token）并进 ctx 后，hit() 里的 render_target 自然能用。失败记到
        # self._pre_error，hit() 据此把该用户的每个请求都标失败——前置没过，压目标毫无意义。
        # pre_mode=per_request 的 target 由 hit() 在每次发请求前单独跑（验证码等一次性凭据）。
        self._pre_error = self.ctx.run_preconditions(targets, pool)

    ApiUser.__init__ = _ctx_init
    return ApiUser, samples, requests


def _run_locust_inprocess(
    targets: list[dict],
    users: int,
    duration_sec: int,
    spawn_rate: int,
    stop_file: str | None = None,
    rps: int | None = None,
    dataset_rows: list[dict[str, str]] | None = None,
    stages: list[dict] | None = None,
    base_vars: dict[str, str] | None = None,
) -> dict[str, Any]:
    """locust 进程内 Environment 跑一轮。**只允许在子进程里调**（会 monkey patch）。

    :param rps: 目标吞吐量；均摊到每用户（``constant_throughput(rps/users)``），None 全速压。
    :param dataset_rows: 参数化数据行（API 层已解析好），一个用户绑定一行（行数不足循环共用）。
    :param stop_file: 父进程约定的停止标记文件：主循环每轮探一次存在性（一个 stat，
        微秒级阻塞，对 gevent 无害），看到就 quit 收工。**不要**换成"起个线程盯 stdin"：
        patch_all 在有第二个线程的进程里直接死锁（模块头与 2026-09-08 探针取证）。

    targets 每项可带接口资产的 ``assertions`` / ``extractors``（db 型断言已在 API 层过滤）：
    每请求渲染（含用户变量）→ 发请求 → 提取变量进本用户上下文 → 断言，失败即
    ``r.failure()`` 且失败消息进样本的 err（summarize 聚成 top_errors 高频错误榜）。
    """
    from locust.env import Environment
    from locust.log import setup_logging

    setup_logging("WARNING", None)

    # 前置 worker 池：仅当有 target 要求 per_request 时才建（on_start 场景 pool=None，
    # run_pre_python_pooled 自动退回一次性子进程，既有行为逐字节不变）。
    pool = _make_pre_pool(targets, users)
    try:
        ApiUser, samples, requests = build_api_user_class(
            targets, dataset_rows, users, rps, base_vars=base_vars, pool=pool
        )
        # 请求历史样本随 metrics 落库（见 summarize 的 request_samples 字段）

        env = Environment(user_classes=[ApiUser])
        env.create_local_runner()
        # 阶梯模式（stages 非空）：**段边界驱动**——每个阶段只调一次 runner.start：
        #   ramp 段开始时给出目标并发 + 爬坡率（users-delta)/ramp_sec，让 locust 自己
        #   在整个 ramp 期间平滑爬坡；hold 段不调（值不变）。
        # 为什么不每 0.2s 按插值调：locust 的 LocalRunner.start 每次调用会 **kill 掉
        # 上一个 spawning greenlet 再重开**（runners.py:549）——0.2s 一次等于爬坡永远
        # 被打断重来，并发到不了目标值，还会引发 spawn 竞态（真机取证：用户阶梯场景
        # 并发恒为 10 上不去 + 卡死）。
        segs = schedule_from(stages, fallback_users=users, fallback_duration=duration_sec)
        stepping = bool(stages)
        # 段表 → (切换时刻, 目标并发, 爬坡率) 的调度点列表（ramp 段一个点，hold 不产点）
        steps: list[tuple[float, int, int]] = []
        for t0, t1, seg_users, seg_from in segs:
            if seg_users != seg_from:
                steps.append((t0, seg_users, max(1, int(round(abs(seg_users - seg_from) / max(t1 - t0, 0.001))))))
        # 起点：恒并发阶梯（无 ramp 段 → steps 为空）用首段目标；有 step 且首段
        # ramp=0（立即到达）时其 hold 段首就是第一个 step 的目标。
        first_step = steps[0] if steps and steps[0][0] == 0.0 else None
        initial = (
            first_step[1]
            if first_step
            else (users_at(segs, 0.0) if stepping else users) or users
        )
        initial = max(1, int(initial or users))  # 兜底：None/0 都不许传给 locust
        # **起步的加压速率也得来自段表**：首段自带爬坡率（steps[0][2]），沿用线程组级
        # spawn_rate 会把段表的语义整个吃掉——2026-09-10 真机取证：首段
        # {users:10, ramp_sec:0, hold_sec:20}（立即到达）配 spawn_rate=1，实际用
        # 1 用户/秒爬了 10 秒才到 10，20 秒的 hold 只剩 10 秒，用户看到的就是
        # 「没持住时间、一个用户一个用户压」。首段**目标**本来就取自段表，只有
        # **速率**漏了没取，是同一处的半截修复。后续阶段走主循环的 steps[i][2]，
        # 本来就是段表速率，所以只有第一段错。
        initial_rate = first_step[2] if first_step else spawn_rate
        env.runner.start(
            user_count=initial if stepping else users,
            # 速率夹到本次要起的人数：ramp_sec=0 时段表算出的是天文数字（除以 0.001），
            # 夹完就是「1 秒内全部到位」，即立即到达的忠实实现。
            spawn_rate=max(1, min(initial_rate, max(1, initial if stepping else users))),
        )
        step_idx = 0
        if first_step:
            step_idx = 1  # 首段已在 initial 里启动

        started = time.time()
        peak_users = 0
        # 逐秒实测并发：循环 0.2s 一圈，同一秒内取高水位（一秒内最多同时在场多少人）。
        # 终态 timeline 与实时 tick **共用这一份**，两张图才同源；拿全程 peak 夹理想
        # 阶梯会把「爬坡没跟上」画成「一上来就满格」。
        users_measured: dict[int, int] = {}
        # 逐秒 tick：TickAggregator 消化新样本，墙钟每过一秒推一帧（SSE 实时图数据源）
        agg = TickAggregator(started, spawn_rate, stages=stages, fallback_duration=duration_sec,
                             users_measured=users_measured)
        while True:
            now_users = env.runner.user_count
            peak_users = max(peak_users, now_users)
            _sec = int(time.time() - started)
            if now_users > users_measured.get(_sec, -1):
                users_measured[_sec] = now_users
            elapsed = time.time() - started
            if stop_file and os.path.exists(stop_file):
                try:
                    os.unlink(stop_file)  # 探到即删：父进程侧也有一份兜底清理，双删无竞态危害
                except OSError:
                    pass
                env.runner.quit()
                break
            if stepping:
                # 段边界驱动：到达下一个阶段的切换时刻才调 start（一次/阶段）
                while step_idx < len(steps) and elapsed >= steps[step_idx][0]:
                    _, target, ramp = steps[step_idx]
                    env.runner.start(user_count=target, spawn_rate=ramp)
                    step_idx += 1
                if elapsed >= schedule_total(segs):
                    break
            elif elapsed >= duration_sec:
                break
            for tick in agg.advance(samples, peak_users):
                sys.stdout.write(TICK_PREFIX + json.dumps(tick, ensure_ascii=False) + "\n")
            sys.stdout.flush()
            time.sleep(0.2)
        peak_users = max(peak_users, env.runner.user_count)
        env.runner.quit()

        return summarize(
            samples,
            elapsed=max(time.time() - started, 0.001),
            users=users,
            peak_users=peak_users,
            spawn_rate=spawn_rate,
            duration_sec=duration_sec,
            engine="locust",
            start_ts=started,
            request_samples=requests,
            stages=stages,
            users_measured=users_measured,
        )
    finally:
        # 池里的 worker 是本进程的子进程。正常路径显式回收；异常/被 kill 时它们的
        # stdin 随本进程消亡而关闭 → _LOOP_TAIL 读到 EOF 自行退出，不会留孤儿。
        if pool is not None:
            pool.close()


def _build_timeline(
    samples: list[dict[str, Any]],
    *,
    start_ts: float,
    elapsed: float,
    peak_users: int,
    spawn_rate: int,
    stages: list[dict] | None = None,
    users_measured: dict[int, int] | None = None,
) -> list[dict[str, Any]]:
    """把带 ts 的样本落成**逐秒**时序：[{sec, rps, avg_rt_ms, errors, users}]。

    - ``rps``：该秒内完成的请求数（桶宽正好 1s，计数即 req/s）；
    - ``avg_rt_ms``：该秒内响应时间均值（无样本记 0）；
    - ``errors``：该秒内失败数；
    - ``users``：该秒的**在场并发**。优先用 ``users_measured``（引擎逐秒采的真实
      ``runner.user_count`` 高水位）；拿不到实测值才退回推算：阶梯按段表插值、
      简单模式按 ``(sec+1)*spawn_rate``，再**夹到真起来的 peak_users**（不夹配置值：
      加压没跑完时报配置值就是谎报，与 concurrency 同口径）。

      推算值的毛病：它用**全程**高水位去夹**每一秒**的理想阶梯，于是只要最后
      爬到过 50，开头那几秒也会被画成满格——实时图（夹当时 peak）如实显示慢爬，
      终态图却是漂亮阶梯，两张图互相矛盾。实测值就是为了消掉这个矛盾。

    只在拿得到 start_ts 且样本带 ts 时才建；否则调用方给空列表。
    """
    usable = [s for s in samples if s.get("ts") is not None]
    n_buckets = max(1, int(elapsed) + (1 if elapsed - int(elapsed) > 1e-9 else 0))
    rps = [0] * n_buckets
    errs = [0] * n_buckets
    rts: list[list[float]] = [[] for _ in range(n_buckets)]
    for s in usable:
        b = int(s["ts"] - start_ts)
        b = 0 if b < 0 else (n_buckets - 1 if b >= n_buckets else b)
        rps[b] += 1
        if not s["ok"]:
            errs[b] += 1
        if s["rt"]:
            rts[b].append(s["rt"])
    # 在场并发：阶梯按段表插值，简单按旧公式（夹到真起来的 peak_users）
    if stages:
        from app.services.perf_scenario import schedule_from, users_at

        segs = schedule_from(stages, fallback_users=1, fallback_duration=int(elapsed) + 1)
        _expected = lambda sec: users_at(segs, sec)
    else:
        _expected = lambda sec: (sec + 1) * max(1, spawn_rate)
    out: list[dict[str, Any]] = []
    for sec in range(n_buckets):
        # 实测值优先：推算值画的是「应该长这样」，实测值才是「真长成这样」。
        # 两者不一致正是用户要看的信息（爬坡没跟上 / 用户死了），拿推算值
        # 盖掉就是把故障画成正常。没实测数据时（旧记录、子进程引擎）逐字节走旧路。
        if users_measured is not None and sec in users_measured:
            active = int(users_measured[sec])
        else:
            active = min(peak_users, _expected(sec)) if peak_users else 0
        out.append(
            {
                "sec": sec,
                "rps": rps[sec],
                "avg_rt_ms": round(statistics.mean(rts[sec]), 2) if rts[sec] else 0,
                "errors": errs[sec],
                "users": active,
            }
        )
    return out


def _percentile(ordered_asc: list[float], q: float) -> float:
    """升序延迟里的 q 分位（0<q≤1）。与旧 p95 同口径（`int(n*q)-1`，下取整、夹到 [0,n-1]）——
    这样报告里「P95 分位柱」与汇总卡片的 `p95_ms` 是**同一个数**，不会一个 18.4 一个 18.5。"""
    if not ordered_asc:
        return 0.0
    idx = max(int(len(ordered_asc) * q) - 1, 0)
    return ordered_asc[min(idx, len(ordered_asc) - 1)]


def _build_histogram(ordered_asc: list[float], *, bins: int = 12) -> list[dict[str, Any]]:
    """把升序延迟切成 `bins` 个等宽区间，返回 [{lo, hi, count}]（延迟分布直方图用）。

    全部相同（hi<=lo）时退化成单桶——否则 width=0 会除零。空延迟返回空列表，
    报告据此跳过这张图（与 timeline 同样的诚实退化）。
    """
    if not ordered_asc:
        return []
    lo, hi = ordered_asc[0], ordered_asc[-1]
    if hi <= lo:
        return [{"lo": round(lo, 2), "hi": round(hi, 2), "count": len(ordered_asc)}]
    width = (hi - lo) / bins
    counts = [0] * bins
    for v in ordered_asc:
        b = int((v - lo) / width)
        b = bins - 1 if b >= bins else (0 if b < 0 else b)  # 最大值落进最后一桶
        counts[b] += 1
    return [
        {"lo": round(lo + i * width, 2), "hi": round(lo + (i + 1) * width, 2), "count": counts[i]}
        for i in range(bins)
    ]


def _build_per_api(samples: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """按样本的 `name`（METHOD URL）分组，出逐接口明细 [{name, count, avg_rt_ms, p95_ms,
    errors, error_rate}]，按请求数降序。没带 name 的样本（历史/无名）跳过——那样返回空列表，
    报告不画这张表。多接口线程组是轮转压的，这张表能看出哪个接口拖了后腿。"""
    groups: dict[str, list[dict[str, Any]]] = {}
    for s in samples:
        name = s.get("name")
        if not name:
            continue
        groups.setdefault(name, []).append(s)
    out: list[dict[str, Any]] = []
    for name, rows in groups.items():
        lat = sorted(x["rt"] for x in rows if x["rt"])
        total = len(rows)
        errs = sum(1 for x in rows if not x["ok"])
        out.append(
            {
                "name": name,
                "count": total,
                "avg_rt_ms": round(statistics.mean(lat), 2) if lat else 0,
                "p95_ms": round(_percentile(lat, 0.95), 2) if lat else 0,
                "errors": errs,
                "error_rate": round(errs / total * 100, 2) if total else 0,
            }
        )
    out.sort(key=lambda r: r["count"], reverse=True)
    return out


def summarize(
    samples: list[dict[str, Any]],
    *,
    elapsed: float,
    users: int,
    peak_users: int,
    spawn_rate: int,
    duration_sec: int,
    engine: str,
    start_ts: float | None = None,
    request_samples: list[dict[str, Any]] | None = None,
    stages: list[dict] | None = None,
    # 引擎逐秒采到的真实并发（{秒: 人数}）。有就用，没就推算——子进程/历史记录
    # 拿不到，不能因此变成必填参数。
    users_measured: dict[int, int] | None = None,
) -> dict[str, Any]:
    """把 [{rt, ok, ts?}] 汇总成 metrics。**两个引擎共用这一份**，否则 locust 与 httpx
    两条路的口径会各自漂移（同一次配置换个引擎数字对不上，谁都不算基线）。

    `concurrency` 报的是**真正启起来的**并发（peak_users）而不是配置值：
    `users / spawn_rate` 大于持续时间时压根到不了满并发，报配置值就是谎报。

    `timeline` 是逐秒时序（RPS/响应时间/错误/并发），供性能报告画时序图；只有样本带
    ``ts`` 且传了 ``start_ts`` 才建得出来，否则为空列表（历史上没带 ts 的调用不受影响）。

    `percentiles`（P50/P90/P95/P99）、`latency_hist`（延迟分布直方图）、`per_api`
    （逐接口明细）供报告画分布图与对比表；有延迟/有 name 就算得出来（不依赖 start_ts）。
    早于这次改造的历史记录没有这几个字段，报告据此跳过对应区块（诚实退化）。
    """
    total = len(samples)
    errors = sum(1 for s in samples if not s["ok"])
    latencies = [s["rt"] for s in samples if s["rt"]]
    per_api = _build_per_api(samples)  # 逐接口明细：独立于延迟，两个分支都带上
    # 高频错误榜：断言失败/连接失败的消息摘要在样本的 err 里（两条引擎都在发请求处采样）。
    # 历史样本/未启用断言的样本没有 err → 空列表，报告按"诚实退化"跳过这块。
    top_errors = summarize_top_errors(samples)
    error_samples = collect_error_samples(samples)
    ramp_sec = round(users / max(1, min(spawn_rate, users)), 2)
    timeline = (
        _build_timeline(
            samples,
            start_ts=start_ts,
            elapsed=elapsed,
            peak_users=peak_users,
            spawn_rate=spawn_rate,
            stages=stages,
            users_measured=users_measured,
        )
        if start_ts is not None
        else []
    )
    base: dict[str, Any] = {
        "total": total,
        "tps": round(total / elapsed, 2),  # 事务处理速度
        "trans_per_sec": round(total / elapsed, 2),
        "errors": errors,
        "error_rate": round(errors / total * 100, 2) if total else 0,
        "concurrency": peak_users,  # 并发量（真起来的）
        "configured_users": users,
        "spawn_rate": spawn_rate,
        "ramp_sec": ramp_sec,
        # 加压没跑完就到点了，说明这次没测到配置的并发——如实标出来，别让人按满并发读数
        "ramp_incomplete": ramp_sec > duration_sec,
        "elapsed_sec": round(elapsed, 2),
        # 被测服务器 CPU 只能在被测端采集（node_exporter 等），平台自身测不到，不造假；
        # 计划配了 metrics_url 时由 perf.run_perf 填真值。
        "cpu_used": None,
        "engine": engine,
        "timeline": timeline,
        "top_errors": top_errors,
        "error_samples": error_samples,
        # 请求历史（View Results Tree 对标）：每条含请求头/参数/体/响应体/断言明细
        "request_samples": request_samples or [],
    }
    if not latencies:
        base.update({"avg_rt_ms": 0, "p95_ms": 0, "min_ms": 0, "max_ms": 0,
                     "percentiles": [], "latency_hist": [], "per_api": per_api})
        return base
    ordered = sorted(latencies)
    base.update(
        {
            "avg_rt_ms": round(statistics.mean(latencies), 2),
            "p95_ms": round(_percentile(ordered, 0.95), 2),
            "min_ms": round(min(latencies), 2),
            "max_ms": round(max(latencies), 2),
            # 分位分布：P50/P90/P95/P99 —— P95 走同一个 _percentile，与上面 p95_ms 同数
            "percentiles": [
                {"label": "P50", "ms": round(_percentile(ordered, 0.50), 2)},
                {"label": "P90", "ms": round(_percentile(ordered, 0.90), 2)},
                {"label": "P95", "ms": round(_percentile(ordered, 0.95), 2)},
                {"label": "P99", "ms": round(_percentile(ordered, 0.99), 2)},
            ],
            "latency_hist": _build_histogram(ordered),
            "per_api": per_api,
        }
    )
    return base


def _run_locust_master(
    users: int,
    duration_sec: int,
    spawn_rate: int,
    stop_file: str | None = None,
    bind_host: str = "127.0.0.1",
    bind_port: int = 5557,
    worker_wait_sec: int = 30,
    config_payload: dict | None = None,
    stages: list[dict] | None = None,
) -> dict[str, Any]:
    """分布式 master：等 worker 连入 → 分发配置 → 统计聚合。**只允许在子进程里调**。

    进程模型（locust 2.24.1，源码核实）：
    * ``env.create_master_runner(bind_host, port)`` 起零代码 master（不跑用户）；
    * worker 连入后 master 通过自定义消息 ``prism_config`` 把 targets/数据行/断言等
      **运行期分发**下去（不落盘、不进 Redis——child_env 的 REDIS_URL 剥离约定不破坏），
      worker ack（``prism_ready``）后 master 才 ``runner.start()``；
    * master 侧没有 ``events.request``（请求只发生在 worker），tick 与终态从
      ``env.stats`` 聚合（worker 每 3s 汇报一次，setup_distributed_stats_event_listeners
      把 worker 的 StatsEntry extend 进 master 的按 epoch 秒桶）——tick 是 3s 粒度、
      latency_hist 无原始延迟样本给空（诚实退化），avg/P50~P99/per_api 可还原。
    * 优雅停止：主循环探 stop-file → ``runner.stop(send_stop_to_client=True)``
      （向所有 worker 广播 stop，比 quit 优雅）。

    :param config_payload: 要分发给 worker 的配置（targets/dataset_rows/rps/users 每份）。
        master 自身只需要一个占位 user class（locust 按类名分发数量）。
    """
    import time as _time
    from locust import HttpUser
    from locust.env import Environment
    from locust.log import setup_logging

    setup_logging("WARNING", None)

    payload = config_payload or {}
    env = Environment(user_classes=[_materialize_placeholder()])
    runner = env.create_master_runner(bind_host, bind_port)

    # ---- 等 worker 连入并分发配置（握手顺序：连入 → 发配置 → 收 ack）----
    deadline = _time.monotonic() + max(1, worker_wait_sec)
    while _time.monotonic() < deadline:
        # clients 是 WorkerNodes（.ready/.running/.spawning/.all 四个视图）；
        # locust 2.24.1 没有 client_count 属性（真机取证：AttributeError）
        if len(runner.clients.all) > 0:
            break
        _time.sleep(0.2)
    if len(runner.clients.all) == 0:
        runner.quit()
        raise RuntimeError(f"等待 {worker_wait_sec}s 没有任何 worker 连入 master")

    acked: set[str] = set()
    ready_greenlet: list[Any] = []

    def _on_prism_ready(**kw) -> None:  # noqa: ANN001  locust 以关键字调用（同 worker 侧）
        msg = kw.get("msg")
        acked.add(getattr(msg, "client_id", "") or "?")
        if ready_greenlet and not ready_greenlet[0]:
            ready_greenlet[0].kill(block=False)

    runner.register_message("prism_ready", _on_prism_ready)
    runner.send_message("prism_config", payload)

    wait_deadline = _time.monotonic() + 10
    while _time.monotonic() < wait_deadline:
        if acked:
            break
        _time.sleep(0.1)
    if not acked:
        runner.quit()
        raise RuntimeError("worker 连入了 master 但没有 ack 配置（版本不一致？）")

    # ---- 开压：runner.start 按类名把用户数分发给各 worker ----
    # 阶梯：段边界驱动（每阶段一次 start，理由见本地引擎——start 会 kill 上一个
    # spawning greenlet，高频调用打断爬坡）。
    segs = schedule_from(stages, fallback_users=users, fallback_duration=duration_sec)
    stepping = bool(stages)
    steps: list[tuple[float, int, int]] = []
    for t0, t1, seg_users, seg_from in segs:
        if seg_users != seg_from:
            steps.append((t0, seg_users, max(1, int(round(abs(seg_users - seg_from) / max(t1 - t0, 0.001))))))
    started = _time.monotonic()
    first_step = steps[0] if stepping and steps and steps[0][0] == 0.0 else None
    initial = (
        first_step[1]
        if first_step
        else (users_at(segs, 0.0) if stepping else users) or users
    )
    initial = max(1, int(initial or users))
    # 起步速率取段表而非线程组级 spawn_rate（同本地引擎，同一个缺陷）：沿用后者
    # 会把首段的「立即到达」降级成 1 用户/秒，白吃掉首段的 hold。
    initial_rate = first_step[2] if first_step else spawn_rate
    runner.start(user_count=initial, spawn_rate=max(1, min(initial_rate, max(1, initial))))
    peak_users = 0
    step_idx = 1 if first_step else 0
    stopped = False
    while True:
        peak_users = max(peak_users, runner.user_count)
        if stop_file and os.path.exists(stop_file):
            try:
                os.unlink(stop_file)
            except OSError:
                pass
            stopped = True
            runner.stop(send_stop_to_client=True)  # 优雅：向 worker 广播 stop
            break
        if stages:
            # 阶梯模式：段边界驱动，到达切换时刻才 start（一次/阶段）
            while step_idx < len(steps) and _time.monotonic() - started >= steps[step_idx][0]:
                _, target, ramp = steps[step_idx]
                runner.start(user_count=target, spawn_rate=ramp)
                step_idx += 1
            if _time.monotonic() - started >= schedule_total(segs):
                break
        elif _time.monotonic() - started >= duration_sec:
            break
        _time.sleep(0.2)
    if not stopped:
        runner.stop(send_stop_to_client=True)
    # stop 是异步收尾（等 worker 把在跑用户清完），给足时间让最终 stats 汇上来
    _stop_deadline = _time.monotonic() + 30
    while runner.user_count > 0 and _time.monotonic() < _stop_deadline:
        _time.sleep(0.2)
    elapsed = _time.monotonic() - started

    metrics = _metrics_from_master_stats(env, elapsed=elapsed, users=users,
                                         peak_users=peak_users,
                                         spawn_rate=spawn_rate,
                                         duration_sec=duration_sec,
                                         stopped=stopped)
    runner.quit()
    return metrics


class _PlaceholderUser:
    """master 侧占位 user class：locust 按类名分发数量，worker 用同名类本地重建。

    **不能**在模块级继承 HttpUser——那等于在本模块 import locust（monkey patch 死锁，
    模块头铁律）。master 子进程里用 :func:`_materialize_placeholder` 把它换成真
    HttpUser 子类；在外层（未 patch 的进程）它只是个普通标记类。
    """

    abstract = True
    host = "http://localhost"


def _materialize_placeholder() -> Any:
    """返回一个继承 HttpUser 的占位类（只在已 monkey patch 的子进程里调用）。

    类名必须与 worker 侧 build_api_user_class 重建的类**同名**（locust 按类名分发
    用户数量，master/worker 两边名字对不上 spawn 就 KeyError——2026-09-08 真机取证）。
    """
    from locust import HttpUser

    return type("ApiUser", (HttpUser,), {"abstract": True, "host": "http://localhost"})


def _metrics_from_master_stats(
    env: Any, *, elapsed: float, users: int, peak_users: int,
    spawn_rate: int, duration_sec: int, stopped: bool,
) -> dict[str, Any]:
    """把 master 聚合的 ``env.stats`` 还原成两引擎同构的 metrics。

    可还原：total/tps/errors/error_rate、avg/min/max（min/max 是聚合近似——locust
    聚合端只保留运行期极值，与单机的样本口径一致）、P50~P99（response_time_percentile）、
    per_api（entries 按 name）、top_errors（errors 按 error message 聚合）。
    不可还原：latency_hist（原始延迟样本只在 worker 侧）→ 空列表诚实退化。
    """
    stats = env.stats
    total_entry = stats.total
    total = int(total_entry.num_requests)
    errors = int(total_entry.num_failures)
    elapsed_s = max(elapsed, 0.001)
    ramp_sec = round(users / max(1, min(spawn_rate, users)), 2)

    # 逐秒时序：master 的 num_reqs_per_sec 键是 epoch 秒（worker extend 时保留桶键）
    buckets = getattr(total_entry, "num_reqs_per_sec", {}) or {}
    err_buckets = getattr(total_entry, "num_failures_per_sec", {}) or {}
    timeline: list[dict[str, Any]] = []
    if buckets:
        base = int(min(buckets))
        n = int(max(buckets)) - base + 1
        for k in range(n):
            sec = base + k
            rps_n = int(buckets.get(sec, 0))
            timeline.append({
                "sec": k, "rps": rps_n, "avg_rt_ms": 0, "errors": int(err_buckets.get(sec, 0)),
                "users": min(peak_users, (k + 1) * max(1, spawn_rate)) if peak_users else 0,
            })

    per_api = []
    for entry in stats.entries.values():
        if entry.num_requests <= 0:
            continue
        name = entry.name or ""
        if entry.method and not name.startswith(entry.method):
            name = f"{entry.method} {name}"
        per_api.append({
            "name": name,
            "count": int(entry.num_requests),
            "avg_rt_ms": round(entry.avg_response_time, 2),
            "p95_ms": round(entry.get_response_time_percentile(0.95), 2),
            "errors": int(entry.num_failures),
            "error_rate": round(entry.num_failures / entry.num_requests * 100, 2)
            if entry.num_requests else 0,
        })
    per_api.sort(key=lambda r: r["count"], reverse=True)

    # 高频错误：locust 聚合端按 (method,name,error) 记 failed 计数
    top_errors: dict[str, int] = {}
    for entry in stats.errors.values():
        msg = getattr(entry, "error", None) and str(entry.error) or ""
        if msg:
            top_errors[msg] = top_errors.get(msg, 0) + int(getattr(entry, "occurrences", 1))
    ranked = sorted(top_errors.items(), key=lambda kv: -kv[1])[:5]

    avg = round(total_entry.avg_response_time, 2) if total else 0
    p95 = round(total_entry.get_response_time_percentile(0.95), 2) if total else 0
    pcts = []
    for label, q in (("P50", 0.50), ("P90", 0.90), ("P95", 0.95), ("P99", 0.99)):
        if total:
            pcts.append({"label": label, "ms": round(total_entry.get_response_time_percentile(q), 2)})

    return {
        "total": total,
        "tps": round(total / elapsed_s, 2),
        "trans_per_sec": round(total / elapsed_s, 2),
        "errors": errors,
        "error_rate": round(errors / total * 100, 2) if total else 0,
        "concurrency": peak_users,
        "configured_users": users,
        "spawn_rate": spawn_rate,
        "ramp_sec": ramp_sec,
        "ramp_incomplete": ramp_sec > duration_sec,
        "elapsed_sec": round(elapsed, 2),
        "cpu_used": None,
        "engine": "locust-distributed",
        **({"engine_note": "压测已被手动停止，指标为停止时刻的部分数据"} if stopped else {}),
        "partial": stopped,
        "avg_rt_ms": avg,
        "p95_ms": p95,
        "min_ms": round(getattr(total_entry, "min_response_time", 0) or 0, 2),
        "max_ms": round(getattr(total_entry, "max_response_time", 0) or 0, 2),
        "percentiles": pcts,
        # 原始延迟样本只在 worker 侧、没有传输通道——诚实退化，报告跳过直方图
        "latency_hist": [],
        "per_api": per_api,
        "top_errors": [{"msg": m, "count": c} for m, c in ranked],
        "timeline": timeline,
        "distributed": True,
    }


def _main() -> int:
    """子进程入口：stdin read() 收完整段配置 JSON（写完即关，保持子进程单线程不变量），
    stdout 用 TICK_PREFIX 推逐秒帧、RESULT_PREFIX 回 metrics（见模块头协议）。

    ``mode`` 字段分流：local（默认，单机 Environment）| master（分布式编排）。
    """
    cfg = json.loads(sys.stdin.read() or "{}")
    if cfg.get("mode") == "master":
        metrics = _run_locust_master(
            int(cfg.get("users") or 1),
            int(cfg.get("duration_sec") or 1),
            int(cfg.get("spawn_rate") or 1),
            stop_file=cfg.get("stop_file"),
            bind_host=cfg.get("bind_host") or "127.0.0.1",
            bind_port=int(cfg.get("bind_port") or 5557),
            worker_wait_sec=int(cfg.get("worker_wait_sec") or 30),
            stages=cfg.get("stages"),
            config_payload={
                "targets": cfg.get("targets") or [],
                "dataset_rows": cfg.get("dataset_rows") or [],
                "base_vars": cfg.get("base_vars") or {},
                "rps": cfg.get("rps"),
                "users": int(cfg.get("users") or 1),
            },
        )
    else:
        metrics = _run_locust_inprocess(
            cfg.get("targets") or [],
            int(cfg.get("users") or 1),
            int(cfg.get("duration_sec") or 1),
            int(cfg.get("spawn_rate") or 1),
            stop_file=cfg.get("stop_file"),
            rps=cfg.get("rps"),
            dataset_rows=cfg.get("dataset_rows"),
            # 阶梯段表必须跟着进本地引擎：漏传 = stepping 关闭 = 并发恒为扁平 users
            stages=cfg.get("stages"),
            base_vars=cfg.get("base_vars"),
        )
    sys.stdout.write(RESULT_PREFIX + json.dumps(metrics, ensure_ascii=False) + "\n")
    sys.stdout.flush()
    return 0


if __name__ == "__main__":
    raise SystemExit(_main())
