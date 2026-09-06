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

父 → 子：stdin 一段 JSON `{targets, users, duration_sec, spawn_rate}`。
子 → 父：stdout 里带 `PRISM_PERF_JSON ` 前缀的那一行是 metrics（locust 自己会往
stderr 打 CPU 告警之类的日志，靠前缀切开，不去猜"最后一行就是结果"）。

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
import time
from typing import Any

from app.core.child_env import build_child_env
from app.runner.builtins import apply_builtins_deep

# 子进程回结果的行前缀：locust 的日志也走 stdout/stderr，不能靠"最后一行"猜
RESULT_PREFIX = "PRISM_PERF_JSON "


def render_target(t: dict) -> dict:
    """每请求渲染一次内置函数（``${$uuid}`` 等），返回渲染后的 target **副本**。

    只渲染**内置函数**、不碰用户变量：压测没有用例上下文，``${username}`` 这类原样留着
    （该由调用点报"名字没解析"，不在这层静默吞掉）；但 ``${$uuid}`` / ``${$timestamp}``
    是纯动态值，不渲染就会让每个请求发同一个字面量——登录接口的 captcha / uuid 于是
    100 个请求全一样，被验证码/参数校验判失败，压出来的是**错误路径**而不是登录性能。

    每次一个**新 cache**：同一请求内 captcha 与 uuid 同值（关联字段要对得上，§5.34），
    请求之间各不相同。url / method 不渲染——url 每请求变会打散 locust 的按名统计，
    压测场景也基本不在 url 里放动态值。两条引擎（locust 子进程 / httpx 降级）都走这一处。
    """
    cache: dict[str, str] = {}
    return {
        **t,
        "headers": apply_builtins_deep(t.get("headers"), cache),
        "params": apply_builtins_deep(t.get("params"), cache),
        "body": apply_builtins_deep(t.get("body"), cache),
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


def run_with_locust(
    targets: list[dict],
    users: int,
    duration_sec: int,
    spawn_rate: int = 1,
) -> dict[str, Any]:
    """在**子进程**里用 locust 跑压测，返回与 `perf._run_load` 同结构的 metrics。

    :param targets: [{method, url, headers, params, body_kind, body}]
    :param users: 并发用户数
    :param duration_sec: 持续秒数
    :param spawn_rate: 每秒启动的用户数
    :raises RuntimeError: 子进程失败 / 超时 / 没吐出结果行——由调用方降级到 httpx
    """
    payload = json.dumps(
        {
            "targets": targets,
            "users": users,
            "duration_sec": duration_sec,
            "spawn_rate": spawn_rate,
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
        proc = subprocess.run(  # noqa: S603
            [sys.executable, "-X", "utf8", __file__],
            input=payload,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            env=child_env,
            # 子进程自己也会到点收工；这里留足够余量，卡住就算失败并降级
            timeout=duration_sec + 60,
        )
    except subprocess.TimeoutExpired as exc:
        raise RuntimeError(f"locust 子进程超时（{duration_sec + 60}s）") from exc

    for line in (proc.stdout or "").splitlines():
        if line.startswith(RESULT_PREFIX):
            return json.loads(line[len(RESULT_PREFIX):])

    tail = ((proc.stderr or "") + (proc.stdout or ""))[-600:]
    raise RuntimeError(f"locust 子进程没有返回指标（exit={proc.returncode}）：{tail}")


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


def _run_locust_inprocess(
    targets: list[dict],
    users: int,
    duration_sec: int,
    spawn_rate: int,
) -> dict[str, Any]:
    """locust 进程内 Environment 跑一轮。**只允许在子进程里调**（会 monkey patch）。"""
    from locust import HttpUser, between, task
    from locust.env import Environment
    from locust.log import setup_logging

    setup_logging("WARNING", None)

    class ApiUser(HttpUser):
        # locust 要求给 host；每个 target 自带绝对 url，这里只是占位，请求走绝对地址
        host = targets[0]["url"] if targets else "http://localhost"
        wait_time = between(0, 0)

        def __init__(self, *a, **kw):
            super().__init__(*a, **kw)
            self._i = 0

        @task
        def hit(self) -> None:
            # 轮转而不是按时间取模：按 time() 取模会让同一瞬间的所有用户都打同一个
            # target，多接口线程组的压力分布跟配置不符
            raw = targets[self._i % len(targets)]
            self._i += 1
            # 每请求渲染内置函数：${$uuid} 等在这里变成真值（否则登录 captcha/uuid 恒同）。
            # name 用**原始 url**（render_target 不动 url），否则统计会按渲染后的值散开。
            t = render_target(raw)
            with self.client.request(
                t["method"],
                t["url"],
                name=f"{raw['method']} {raw['url']}",
                catch_response=True,
                **_request_kwargs(t),
            ) as r:
                if r.status_code >= 400:
                    r.failure(f"HTTP {r.status_code}")

    env = Environment(user_classes=[ApiUser])
    samples: list[dict[str, Any]] = []

    def _on_request(request_type, name, response_time, response_length, exception=None, **kw):
        # ts 记完成时刻（绝对 time.time()）：summarize 用它减去 start_ts 落到逐秒桶里，
        # 画 RPS / 响应时间时序。两条引擎都记 ts，时序图口径才一致。
        # name 记「METHOD URL」（listener 收到的就是我们传的原始 url），summarize 用它
        # 做逐接口明细——两条引擎同格式，per_api 口径才一致。
        samples.append(
            {"rt": response_time or 0, "ok": exception is None, "ts": time.time(), "name": name}
        )

    env.events.request.add_listener(_on_request)
    env.create_local_runner()
    env.runner.start(user_count=users, spawn_rate=max(1, min(spawn_rate, users)))

    started = time.time()
    peak_users = 0
    while time.time() - started < duration_sec:
        peak_users = max(peak_users, env.runner.user_count)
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
    )


def _build_timeline(
    samples: list[dict[str, Any]],
    *,
    start_ts: float,
    elapsed: float,
    peak_users: int,
    spawn_rate: int,
) -> list[dict[str, Any]]:
    """把带 ts 的样本落成**逐秒**时序：[{sec, rps, avg_rt_ms, errors, users}]。

    - ``rps``：该秒内完成的请求数（桶宽正好 1s，计数即 req/s）；
    - ``avg_rt_ms``：该秒内响应时间均值（无样本记 0）；
    - ``errors``：该秒内失败数；
    - ``users``：按加压节奏推出的**在场并发**——第 i 个用户在 i/spawn_rate 秒入场，
      故到第 ``sec`` 秒末已入场 ``(sec+1)*spawn_rate`` 个，**夹到真起来的 peak_users**
      （不夹配置值：加压没跑完时报配置值就是谎报，与 concurrency 同口径）。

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
    out: list[dict[str, Any]] = []
    for sec in range(n_buckets):
        active = min(peak_users, (sec + 1) * max(1, spawn_rate)) if peak_users else 0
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
    ramp_sec = round(users / max(1, min(spawn_rate, users)), 2)
    timeline = (
        _build_timeline(
            samples,
            start_ts=start_ts,
            elapsed=elapsed,
            peak_users=peak_users,
            spawn_rate=spawn_rate,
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


def _main() -> int:
    """子进程入口：stdin 收配置，stdout 用 RESULT_PREFIX 回 metrics。"""
    cfg = json.loads(sys.stdin.read() or "{}")
    metrics = _run_locust_inprocess(
        cfg.get("targets") or [],
        int(cfg.get("users") or 1),
        int(cfg.get("duration_sec") or 1),
        int(cfg.get("spawn_rate") or 1),
    )
    sys.stdout.write(RESULT_PREFIX + json.dumps(metrics, ensure_ascii=False) + "\n")
    sys.stdout.flush()
    return 0


if __name__ == "__main__":
    raise SystemExit(_main())
