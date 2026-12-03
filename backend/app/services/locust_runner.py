"""基于 Locust 的性能执行器：父进程只探测，真跑在子进程。

`import locust` 会执行 `gevent.monkey.patch_all()`，在已有第二个线程的进程里
（uvicorn 必然有）会死锁。所以两条硬规矩：
1. `locust_available()` 只用 `find_spec` 探，绝不 import。
2. 真跑走 subprocess：子进程只有主线程，patch_all 在那里安全；进程退出后补丁消失。

子进程协议：父→子 stdin 一段 JSON 配置（写完即关，子进程 import locust 前必须单线程，
不能起监视线程）；子→父 stdout 两类前缀行：`PRISM_PERF_TICK`（逐秒进度帧，SSE 数据源）、
`PRISM_PERF_JSON`（终帧 metrics）。停止走 stop-file：父进程创建标记文件，子进程每 0.2s
stat 一次，看到就 quit（不用 stdin 行协议会起线程死锁，不用本地 socket 会撞 Windows 防火墙）。

targets 每项 = {method, url, headers, params, body_kind, body}。用户变量不渲染（无用例上下文），
内置函数每请求渲染（否则 captcha/uuid 恒为同一字面量被判失败）。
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

from app.core.child_env import build_child_env
from app.runner.varsub import render_deep
from app.services.perf_histogram import bucketize
from app.services import perf_scenario
from app.services.perf_scenario import (
    REQUEST_SAMPLES_CAP,
    UserContext,
    build_steps,
    collect_error_samples,
    initial_start,
    record_request_sample,
    effective_duration,
    response_dict,
    schedule_from,
    schedule_total,
    summarize_top_errors,
    users_at,
)

# 结果/进度帧前缀：locust 日志也走 stdout/stderr，靠前缀切开而非猜"最后一行"
RESULT_PREFIX = "PRISM_PERF_JSON "
# 逐秒进度帧前缀（SSE 数据源），结构见 TickAggregator.advance
TICK_PREFIX = "PRISM_PERF_TICK "


def render_target(t: dict, variables: dict[str, Any] | None = None, cache: dict[str, str] | None = None) -> dict:
    """每请求渲染一次占位符，返回渲染后的 target 副本。

    渲染走 ``varsub.render_deep``：用户变量先行、内置函数随后。不存在的名字原样留着
    （由调用点报错），``${$uuid}`` 等动态值必须渲染，否则每请求发同一字面量、被验证码判失败。

    :param cache: 一次请求的内置函数求值作用域。调用方每请求给新 dict，同时喂给请求渲染
        与断言求值，使请求与断言里的 ``${$uuid}`` 同值；不传则本函数自建。
    url / method 不渲染（url 每请求变会打散 locust 按名统计）。两条引擎共用这一处。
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
    """把带 ts 的样本流聚成逐秒 tick 帧——两条引擎共用。

    tick 与 summarize 的 timeline 同构（`{sec, rps, avg_rt_ms, errors, users}`，另带累计
    total / error_rate），前端实时图吃 tick、终态吃 timeline，两段曲线可无缝拼接。

    用法：引擎每轮把新增样本喂给 `advance()`，返回自上次以来所有已完整的秒桶
    （第 k 秒的桶等墙钟过了 k+1 才发）。样本只追加、游标只在调用线程推进，靠 GIL 隔离无需锁。
    """

    def __init__(self, start_ts: float, spawn_rate: int, now_fn: Any = None,
                 stages: list[dict] | None = None, fallback_duration: int = 1,
                 users_measured: dict[int, int] | None = None):
        self._start_ts = start_ts
        self._spawn_rate = max(1, spawn_rate)
        # 引擎逐秒实测并发的引用（不拷贝）：引擎边跑边写、这里边读；不传则退回推算。
        self._users_measured = users_measured
        # 阶梯模式 users 按段表算，简单模式按 (sec+1)*spawn_rate。
        self._stages = stages or None
        self._fallback_duration = fallback_duration
        # now_fn 可注入：测试里给确定性的"现在"，整秒边界不抖。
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

        实测优先是为了让实时图与终态图同源——推算取那秒起点的段表值、实测取那秒内高水位，
        两者口径不同会让爬坡段的两张曲线对不上。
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

    分位/直方图/逐接口明细要原始延迟样本，tick 里没有——如实给空（诚实退化）。
    avg_rt 用逐桶均值按请求数加权，与 summarize 口径一致。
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
    spawn_rate: float = 1,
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
        # 子进程 sys.path[0] 是 app/services，够不到 app.runner.builtins；把 backend 根
        # 塞进 PYTHONPATH（本文件上溯三级 services→app→backend）。
        backend_root = os.path.dirname(
            os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        )
        # 压测脚本会 import app.runner.builtins：给 PYTHONPATH，但不给 SECRET_KEY / DATABASE_URL。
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
    # 兜底看门狗：readline 阻塞，子进程卡死不出行时只有 kill 能让它 EOF。
    # 按有效时长算（阶梯总长可远超 duration_sec）。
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

    返回 None 时 ``run_pre_python_pooled`` 退回一次性子进程，on_start 场景不多开常驻进程。
    池大小取 ``min(CPU 核数, 并发数)``：OCR 前置是 CPU 密集型，多开只会互相抢 CPU。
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

    Windows 上 gevent 没有异步管道：子进程的 stdin.flush / stdout.readline / stderr 排空
    全派到 hub.threadpool 的真实线程；默认 maxsize=10，每 worker 长期占 1 槽（stderr 排空
    恒阻塞读）、调用期间再占 1（stdout.readline），池一大就互相饿死。

    调大安全：这些线程只阻塞在管道读写、不持 GIL；只撑大不调小。
    非 gevent 环境直接返回。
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
    """构建压测用的动态 HttpUser 类。只允许在 locust 子进程里调（会 monkey patch）。

    本地引擎与分布式 worker 共用这一工厂：locust 分布式只按类名分发用户数量、不序列化类本身，
    worker 用同一工厂在本地重建同名类即可，targets/数据行/断言/提取器随配置消息到达。

    每请求：渲染（请求与断言共用 cache）→ 发请求 → 提取变量 → 断言，失败即 ``r.failure()``。
    采样在 hit() 本体（samples 经返回值注入的 list 承载；master 模式传 None 不采）。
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
            # 轮转而非按时间取模：取模会让同瞬间所有用户打同一 target，压力分布不符
            raw = targets[self._i % len(targets)]
            self._i += 1
            # per_request 前置必须在 render_target 之前跑（脚本产出的变量要被本次 ${var} 渲染）；
            # 失败只影响本次请求，不报销整个用户（验证码偶尔识别不出是常态）。
            per_req_err = self.ctx.run_precondition_for(raw, pool)
            # 每请求渲染：用户变量先行、内置函数随后；请求与断言共用 cache，${$uuid} 才同值。
            cache: dict[str, str] = {}
            t = render_target(raw, self.ctx.variables, cache)
            name = f"{raw['method']} {raw['url']}"
            t0 = time.time()
            ok = False
            # 前置失败：直接按失败采样、不真发请求（发了也全 4xx 污染指标）。
            # per_request 失败优先（更具体），其次是整个用户的 on_start 失败。
            err: str | None = per_req_err or getattr(self, "_pre_error", None)
            assertion_rows: list[dict] = []
            status_code = None
            body: Any = ""
            if err is not None:
                duration_ms = 0
                samples.append(perf_scenario.build_sample(rt=0, ok=False, name=name, err=err))
                record_request_sample(
                    requests,
                    perf_scenario.build_request_sample(
                        name=name, t=t, rt_ms=0, ok=False, err=err,
                    ),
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
            samples.append(perf_scenario.build_sample(
                rt=duration_ms, ok=ok, name=name, err=err,
                status_code=status_code, body=body,
            ))
            # 请求历史样本（View Results Tree 对标）：上限由 config 控制，满了失败顶替成功
            record_request_sample(
                requests,
                perf_scenario.build_request_sample(
                    name=name, t=t, rt_ms=duration_ms, ok=ok, err=err,
                    status_code=status_code, body=body,
                    assertion_rows=assertion_rows or None,
                ),
                cap=REQUEST_SAMPLES_CAP,
            )

    if rps:
        per_user = max(float(rps), 0.001) / max(users, 1)
        ApiUser.wait_time = constant_throughput(per_user)

    # 每用户上下文：locust 顺序 spawn，__init__ 后按序领数据行（cycle 语义：行不足则共用）
    _orig_init = ApiUser.__init__

    def _ctx_init(self, *a, **kw):
        _orig_init(self, *a, **kw)
        self._i = 0
        # 项目全局变量打底，数据行同名键覆盖（行是这个用户的专属身份，优先级更高）
        _row = rows[len(contexts) % len(rows)] if rows else None
        self.ctx = UserContext({**(base_vars or {}), **(_row or {})})
        contexts.append(self.ctx)
        # 接口级前置：只跑 pre_mode=on_start 的（默认），每用户启动一次；变量并进 ctx 供 hit() 用。
        # 失败记 self._pre_error，hit() 据此把该用户每个请求标失败。per_request 的由 hit() 单独跑。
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
    """locust 进程内 Environment 跑一轮。只允许在子进程里调（会 monkey patch）。

    :param rps: 目标吞吐量，均摊到每用户；None 全速压。
    :param dataset_rows: 参数化数据行（API 层已解析），一个用户绑定一行（行不足循环共用）。
    :param stop_file: 停止标记文件：主循环每轮 stat 一次（对 gevent 无害），看到就 quit。
        不要换成"起线程盯 stdin"：patch_all 在有第二个线程的进程里死锁。

    targets 每项可带 ``assertions`` / ``extractors``：每请求渲染 → 发请求 → 提取 → 断言，
    失败即 ``r.failure()``，消息进样本 err（summarize 聚成 top_errors）。
    """
    from locust.env import Environment
    from locust.log import setup_logging

    setup_logging("WARNING", None)

    # 前置 worker 池：仅当有 target 要求 per_request 时才建（否则 pool=None 退回一次性子进程）。
    pool = _make_pre_pool(targets, users)
    try:
        ApiUser, samples, requests = build_api_user_class(
            targets, dataset_rows, users, rps, base_vars=base_vars, pool=pool
        )
        # 请求历史样本随 metrics 落库（见 summarize 的 request_samples 字段）

        env = Environment(user_classes=[ApiUser])
        env.create_local_runner()
        # 阶梯模式（stages 非空）：段边界驱动，每阶段只调一次 runner.start（ramp 段给目标并发+爬坡率）。
        # 不每 0.2s 按插值调：LocalRunner.start 每次会 kill 上一个 spawning greenlet 再重开，
        # 高频调用会打断爬坡、并发到不了目标值还引发 spawn 竞态。
        segs = schedule_from(stages, fallback_users=users, fallback_duration=duration_sec)
        stepping = bool(stages)
        # 段表 → 调度点与起步参数：单源在 perf_scenario（本地/主从共用）
        steps = build_steps(segs)
        initial, initial_rate = initial_start(segs, stepping, users, spawn_rate)
        env.runner.start(
            user_count=initial if stepping else users,
            # 速率夹到本次要起的人数：ramp_sec=0 时段表算出天文数字，夹完即"1 秒内全部到位"
            spawn_rate=max(0.001, min(initial_rate, max(1, initial if stepping else users))),
        )
        first_step = bool(stepping and steps and steps[0][0] == 0.0)
        step_idx = 1 if first_step else 0  # 首段已在 initial 里启动

        started = time.time()
        peak_users = 0
        # 逐秒实测并发：0.2s 一圈取该秒高水位；终态 timeline 与实时 tick 共用这一份，两图才同源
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
        # 池 worker 是本进程子进程：正常路径显式回收；异常/被 kill 时其 stdin 关闭、自行 EOF 退出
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
    """把带 ts 的样本落成逐秒时序：[{sec, rps, avg_rt_ms, errors, users}]。

    ``users`` 是该秒在场并发：优先用 ``users_measured``（引擎逐秒采的真实高水位），
    拿不到才退回推算（阶梯按段表插值、简单按 ``(sec+1)*spawn_rate``），再夹到 peak_users。
    推算值用全程高水位夹每一秒的理想阶梯，会把慢爬画成满格——实测值消掉这个矛盾。
    只在有 start_ts 且样本带 ts 时才建。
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
        # 实测值优先：推算画的是"应该长这样"、实测才是"真长成这样"，不一致正是要看的信息。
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
    """升序延迟里的 q 分位（0<q≤1）。与 p95_ms 同口径（`int(n*q)-1`，下取整、夹到 [0,n-1]），
    使报告分位柱与汇总卡片同数。"""
    if not ordered_asc:
        return 0.0
    idx = max(int(len(ordered_asc) * q) - 1, 0)
    return ordered_asc[min(idx, len(ordered_asc) - 1)]


def _build_histogram(ordered_asc: list[float], *, bins: int = 12) -> list[dict[str, Any]]:
    """把升序延迟切成 `bins` 个等宽区间，返回 [{lo, hi, count}]。

    全部相同（hi<=lo）时退化成单桶（否则 width=0 除零）；空延迟返回空列表（诚实退化）。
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
    """按样本 `name`（METHOD URL）分组出逐接口明细，按请求数降序。
    没带 name 的样本跳过。多接口线程组轮转压，这张表看得出哪个接口拖后腿。"""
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
    # 引擎逐秒采到的真实并发（{秒: 人数}）；有就用没就推算，不设为必填。
    users_measured: dict[int, int] | None = None,
) -> dict[str, Any]:
    """把 [{rt, ok, ts?}] 汇总成 metrics。两个引擎共用，否则 locust 与 httpx 口径会漂移。

    ``concurrency`` 报真正启起来的并发（peak_users）而非配置值：加压没跑完时报配置值是谎报。
    ``timeline`` 逐秒时序，只有样本带 ts 且传 start_ts 才建，否则空列表。
    ``percentiles`` / ``latency_hist`` / ``per_api`` 有延迟/有 name 就算得出，历史记录缺字段时诚实退化。
    """
    total = len(samples)
    errors = sum(1 for s in samples if not s["ok"])
    latencies = [s["rt"] for s in samples if s["rt"]]
    per_api = _build_per_api(samples)  # 逐接口明细：独立于延迟，两个分支都带上
    # 高频错误榜：错误消息在样本 err 里；无 err（历史/未启用断言）则空列表、诚实退化。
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
        # 加压没跑完就到点：如实标出，别让人按满并发读数
        "ramp_incomplete": ramp_sec > duration_sec,
        "elapsed_sec": round(elapsed, 2),
        # 被测服务器 CPU 只能在被测端采集，平台测不到；配了 metrics_url 时由 perf.run_perf 填真值。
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
                     "percentiles": [], "latency_hist": [], "per_api": per_api,
                     "response_times": {}})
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
            # 可合并直方图（跨机 PPA 聚合的唯一依据）：桶键纯由数值决定，
            # 故多机 {桶键:计数} 可逐键相加，且与「拼样本再桶化」逐字节相等。
            "response_times": bucketize(latencies),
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
    """分布式 master：等 worker 连入 → 分发配置 → 统计聚合。只允许在子进程里调。

    进程模型（locust 2.24.1）：
    * ``create_master_runner`` 起零代码 master；
    * worker 连入后经自定义消息 ``prism_config`` 运行期分发 targets/断言等（不落盘、不进 Redis），
      收到 ``prism_ready`` ack 后才 ``runner.start()``；
    * master 侧无 ``events.request``，tick 与终态从 ``env.stats`` 聚合（worker 每 3s 汇报，故 tick 3s 粒度、
      latency_hist 无样本给空、其余可还原）；
    * 优雅停止：探 stop-file → ``runner.stop(send_stop_to_client=True)`` 向 worker 广播。

    :param config_payload: 分发给 worker 的配置；master 自身只需占位 user class（按类名分发数量）。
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
    # 阶梯：段边界驱动，每阶段一次 start（理由见本地引擎）。
    segs = schedule_from(stages, fallback_users=users, fallback_duration=duration_sec)
    stepping = bool(stages)
    # 段表 → 调度点与起步参数：单源在 perf_scenario（与本地引擎共用）
    steps = build_steps(segs)
    started = _time.monotonic()
    initial, initial_rate = initial_start(segs, stepping, users, spawn_rate)
    runner.start(user_count=initial, spawn_rate=max(1, min(initial_rate, max(1, initial))))
    first_step = bool(stepping and steps and steps[0][0] == 0.0)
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


def _materialize_placeholder() -> Any:
    """返回继承 HttpUser 的占位类（只在已 monkey patch 的子进程里调用）。

    类名必须与 worker 侧重建的类同名（locust 按类名分发用户数量，对不上会 KeyError）。
    """
    from locust import HttpUser

    return type("ApiUser", (HttpUser,), {"abstract": True, "host": "http://localhost"})


def _metrics_from_master_stats(
    env: Any, *, elapsed: float, users: int, peak_users: int,
    spawn_rate: int, duration_sec: int, stopped: bool,
) -> dict[str, Any]:
    """把 master 聚合的 ``env.stats`` 还原成两引擎同构的 metrics。

    可还原 total/tps/errors、avg/min/max（聚合近似）、P50~P99、per_api、top_errors；
    latency_hist 的原始样本只在 worker 侧 → 空列表诚实退化。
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
    """子进程入口：stdin read() 收完整配置 JSON，stdout 用前缀推 tick / 回 metrics（见模块头）。
    ``mode`` 字段分流：local（默认，单机）| master（分布式）。
    """
    cfg = json.loads(sys.stdin.read() or "{}")
    if cfg.get("mode") == "master":
        metrics = _run_locust_master(
            int(cfg.get("users") or 1),
            int(cfg.get("duration_sec") or 1),
            float(cfg.get("spawn_rate") or 1),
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
            float(cfg.get("spawn_rate") or 1),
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
