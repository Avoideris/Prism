"""并发压测的 httpx 降级引擎。

分工：装了 locust 走 locust（见 locust_runner），本模块是没装 locust / 子进程失败时的降级路——
每用户一个线程、一个 httpx.Client。两条路的指标汇总共用 `locust_runner.summarize`，避免口径漂移。
执行引擎归 services（API 只管校验编排），否则 services import API 会循环导入。
"""
from __future__ import annotations

import threading
import time
from typing import Any, Callable

import httpx

from app.services import locust_runner, perf_scenario
from app.services.perf_scenario import effective_duration, schedule_from, schedule_total, users_at

_SSL_CTX = None
_SSL_LOCK = threading.Lock()


def _shared_ssl_context():
    """全局共享一个 SSL 上下文，给 httpx.Client 复用。

    `httpx.Client()` 每构造一次就重建 SSL 上下文（读 CA bundle），本机实测 550~740ms 一个，
    与目标是否 https 无关。压测每用户一个 client，50 并发就是几十秒全落在测量窗口。
    传预建好的上下文进去后同样构造只需 1.6ms。
    """
    global _SSL_CTX
    with _SSL_LOCK:
        if _SSL_CTX is None:
            _SSL_CTX = httpx.create_ssl_context()
    return _SSL_CTX


def _httpx_kwargs(t: dict) -> dict:
    """target 里的 headers/params/body → httpx 关键字（body_kind 口径见 app.core.body）。"""
    kw: dict = {}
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
        kw["content"] = body.encode("utf-8")
    return kw


def _run_load(
    targets: list[dict],
    users: int,
    duration_sec: int,
    spawn_rate: int = 1,
    on_tick: Callable[[dict], None] | None = None,
    stop_event: threading.Event | None = None,
    rps: int | None = None,
    dataset_rows: list[dict[str, str]] | None = None,
    stages: list[dict] | None = None,
    base_vars: dict[str, str] | None = None,
) -> dict:
    """并发压测的 httpx 降级实现（同步，放线程池执行）。

    :param targets: [{method, url, headers, params, body_kind, body, assertions?, extractors?}]
    :param users: 并发数
    :param duration_sec: 持续秒数
    :param spawn_rate: 每秒启动的用户数——与 locust 同义：第 i 个用户在 i/spawn_rate 秒入场，
        总时长从起点算（含加压期）。
    :param on_tick: 可选回调，每完整一秒收到一帧逐秒 tick（SSE 实时图数据源）。
        不传则不起监听线程——没人听就别为它烧轮询。
    :param stop_event: 可选 threading.Event，置位后所有 worker 在下一个请求前收工，
        用已采样本 summarize 出部分指标（提前停止不是失败，调用方按 status=stopped 记）。
    :param rps: 目标吞吐量，均摊到每用户（与 locust constant_throughput 同语义）。
    :param dataset_rows: 参数化数据行，一个用户绑定一行（user_index % 行数）。

    断言/提取与 locust 引擎共用 perf_scenario.UserContext：每 worker 一份变量上下文
    （数据行打底、提取产出累积），请求渲染 → 发请求 → 构造响应 dict → 提取 → 断言，
    失败消息进样本 err（summarize 聚成 top_errors）。与 locust 两条路的口径才一致。
    """
    import concurrent.futures

    samples: list[dict] = []  # list.append 在 CPython 下是原子的，够用；不另加锁
    requests: list[dict] = []  # 请求历史池（View Results Tree 对标）
    started_users = 0
    # started_users 只增不减（累计入场）；live_users 才是此刻在跑的 worker 数，
    # 逐秒高水位落进 users_measured，终态 timeline 用它而非理想阶梯推算。
    live_users = 0
    _users_lock = threading.Lock()
    users_measured: dict[int, int] = {}
    ssl_ctx = _shared_ssl_context()  # 首次构建约 700ms，必须在计时开始前付掉
    # 阶梯模式：deadline 用段表总长（阶梯总长可以远超遗留 duration_sec 字段）
    deadline = time.time() + effective_duration(stages, duration_sec)
    rate = max(1, min(spawn_rate, users))
    stopped = stop_event.is_set if stop_event is not None else (lambda: False)
    # 目标 RPS 均摊到每用户：每请求后睡 1/(rps/并发) 秒；入睡也看 stop_event。
    # 分母用 exec_users 而非 users：阶梯下真正在跑的是 exec_users 个，用小分母会超出目标 RPS。
    rows = dataset_rows or []
    # 阶梯：沿段表 0.2s 步进扫描并发曲线，名额出现=入场、消失=退场。简单模式：入场=idx/spawn_rate，无退场。
    segs = schedule_from(stages, fallback_users=users, fallback_duration=duration_sec)
    stepping = bool(stages)
    total = schedule_total(segs)
    entry_exit: list[tuple[float, float | None]] = []
    # 阶梯下并发上限是段表峰值而非 users 字段（后者是非阶梯配置）。否则本引擎只压 users、
    # locust 走段表能压到峰值，同配置换引擎数字对不上、降级成静默缩水。
    exec_users = max(users, max((int(s[2]) for s in segs), default=0)) if stepping else users
    exec_users = max(1, exec_users)
    per_user_interval = (exec_users / rps) if rps else 0.0
    if stepping:
        t = 0.0
        count = 0
        while t <= total + 0.2:
            cur = min(users_at(segs, t), exec_users)
            for _ in range(max(0, cur - count)):
                entry_exit.append((t, None))
            if cur < count:  # 回落：最早入场的多余席位先退
                for j in range(count - 1, cur - 1, -1):
                    if j < len(entry_exit) and entry_exit[j][1] is None:
                        entry_exit[j] = (entry_exit[j][0], t)
            count = min(count, cur) if cur < count else max(count, cur)
            t += 0.2
        while len(entry_exit) < exec_users:
            entry_exit.append((total + 1.0, None))

    # 前置 worker 池：仅当有 target 要求 per_request 时才建。名为 pre_pool（pool 已被 ThreadPoolExecutor 占用）。
    pre_pool = locust_runner._make_pre_pool(targets, exec_users)

    def worker(idx: int) -> None:
        nonlocal started_users, live_users
        if stepping:
            entry, exit_at = entry_exit[idx] if idx < len(entry_exit) else (total + 1.0, None)
            delay = entry
            my_deadline = (t_start + exit_at) if exit_at is not None else deadline
            if exit_at is not None and exit_at <= 0:
                return
            if delay > 0:
                if time.time() + delay >= deadline:
                    return
                time.sleep(delay)
                if stopped():
                    return
        else:
            my_deadline = deadline
            delay = idx / rate
            if delay:
                if time.time() + delay >= deadline:
                    return  # 加压没轮到它就到点了，别记进 started_users（并发量要报真的）
                time.sleep(delay)
                if stopped():
                    return  # 睡醒发现已被叫停：同样别计入在场并发
        with _users_lock:
            started_users += 1
            live_users += 1
        try:
            # 一个 worker 一份变量上下文；项目全局变量打底、数据行同名键覆盖
            _row = rows[idx % len(rows)] if rows else None
            ctx = perf_scenario.UserContext({**(base_vars or {}), **(_row or {})})
            # 接口级前置：只跑 pre_mode=on_start 的（默认），每用户启动一次；失败则该用户后续请求全标错。
            # 变量并进 ctx 供后续渲染。per_request 的在下面每次发请求前单独跑。
            pre_error = ctx.run_preconditions(targets, pre_pool)
            with httpx.Client(timeout=10, trust_env=False, verify=ssl_ctx) as client:
                i = 0
                while time.time() < my_deadline and not stopped():
                    # 每请求渲染，与 locust 走同一处 render_target；name 用原始 method+url（渲染后会打散统计）。
                    raw = targets[i % len(targets)]
                    i += 1
                    # per_request 前置必须在 render_target 之前跑，脚本产出的变量才能被本次 ${var} 渲染。
                    per_req_err = ctx.run_precondition_for(raw, pre_pool)
                    cache: dict[str, str] = {}
                    t = locust_runner.render_target(raw, ctx.variables, cache)
                    name = f"{raw.get('method', '')} {raw.get('url', '')}".strip()
                    t0 = time.time()
                    ok = False
                    # per_request 失败优先（更具体）：只算这一次；on_start 失败报销该用户整场。
                    err: str | None = per_req_err or pre_error
                    status_code = None
                    body: Any = ""
                    if err:
                        # 前置失败不真发请求（发了全 4xx 污染指标），直接按失败采样。
                        # on_start 失败再睡一拍避免空转；per_request 失败不睡（已花了取图+OCR 的真实耗时）。
                        samples.append(perf_scenario.build_sample(
                            rt=0, ok=False, name=name, err=err,
                        ))
                        if per_req_err is None:
                            time.sleep(min(per_user_interval, 1.0) if per_user_interval else 0.2)
                        continue
                    try:
                        resp = client.request(t["method"], t["url"], **_httpx_kwargs(t))
                        duration_ms = int((time.time() - t0) * 1000)
                        status_code = resp.status_code
                        try:
                            body = resp.json()
                        except Exception:  # noqa: BLE001  非 JSON 原文进断言（contains/regex 用）
                            body = resp.text or ""
                        resp_dict = perf_scenario.response_dict(
                            status_code=resp.status_code, headers=resp.headers,
                            cookies=resp.cookies, body=body,
                        )
                        ok, err, assertion_rows = ctx.evaluate(
                            raw.get("assertions"), raw.get("extractors"),
                            resp_dict, duration_ms, cache=cache,
                        )
                        perf_scenario.record_request_sample(
                            requests,
                            perf_scenario.build_request_sample(
                                name=name, t=t, rt_ms=duration_ms, ok=ok, err=err,
                                status_code=status_code, body=body,
                                assertion_rows=assertion_rows or None,
                            ),
                            cap=perf_scenario.REQUEST_SAMPLES_CAP,
                        )
                    except Exception as exc:  # noqa: BLE001  连接失败也是一次有效样本
                        duration_ms = int((time.time() - t0) * 1000)
                        err = f"连接失败: {type(exc).__name__}: {exc}"
                    samples.append(perf_scenario.build_sample(
                        rt=duration_ms, ok=ok, name=name, err=err,
                        status_code=status_code, body=body,
                    ))
                    if per_user_interval and not stopped():
                        time.sleep(per_user_interval)
        finally:
            # 无论正常到点/被叫停/抛异常，退场都要记账，漏减即并发虚高
            with _users_lock:
                live_users -= 1

    t_start = time.time()
    # 传 stages：否则 tick 的并发列回退到简单公式，与本引擎按 entry_exit 的曲线对不上。
    # 传同一个 users_measured：实时图与终态图同源。
    agg = locust_runner.TickAggregator(
        t_start, rate, stages=stages, fallback_duration=duration_sec,
        users_measured=users_measured,
    )
    done_evt = threading.Event()

    def _ticker() -> None:
        """半秒一拍推逐秒 tick。桶按墙钟整秒发（advance 内部判定），半秒睡足够及时。"""
        while not done_evt.is_set():
            _sec = int(time.time() - t_start)
            if live_users > users_measured.get(_sec, -1):
                users_measured[_sec] = live_users
            for tick in agg.advance(samples, max(started_users, 0)) if on_tick else ():
                try:
                    on_tick(tick)
                except Exception:  # noqa: BLE001  回调坏了不能掀翻压测
                    pass
            time.sleep(0.5)

    # 采样线程无条件起：实时 tick 只在有 on_tick 时推，但逐秒并发实测两边都要，
    # 否则没订阅 SSE 的跑法终态曲线又退回推算值。
    ticker = threading.Thread(target=_ticker, daemon=True)
    ticker.start()
    try:
        # 线程数 = exec_users（阶梯取段表峰值）：少一个线程就少一个并发席位
        with concurrent.futures.ThreadPoolExecutor(max_workers=exec_users) as pool:
            futures = [pool.submit(worker, i) for i in range(exec_users)]
            concurrent.futures.wait(futures)
    finally:
        done_evt.set()
        # 等采样线程收手（0.5s 一圈），否则 users_measured 会在 summarize 读时被写到半截
        ticker.join(timeout=1.5)
        # 前置 worker 池随本轮压测回收（None = 本轮没有 per_request 前置，不必回收）
        if pre_pool is not None:
            pre_pool.close()

    # 峰值并发 = 实测在场高水位，不用 started_users（只增不减，ramp-down 会虚高）。采样线程已 join，读取安全。
    peak_users = max(users_measured.values(), default=live_users)

    return locust_runner.summarize(
        samples,
        elapsed=max(time.time() - t_start, 0.001),
        users=users,
        peak_users=peak_users,
        spawn_rate=spawn_rate,
        duration_sec=duration_sec,
        engine="httpx",
        start_ts=t_start,
        request_samples=requests,
        # 不传 stages 则终态 timeline 在阶梯模式按简单公式画并发，与段表无关
        stages=stages,
        users_measured=users_measured,
    )
