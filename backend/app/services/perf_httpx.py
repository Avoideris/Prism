"""并发压测的 httpx 降级引擎（从 api/v1/perf.py 搬家而来，2026-09-08）。

**为什么要搬**：/perf/run 改后台执行后，调度职责在 services/perf_runs.py，它要同时
调 locust 引擎与 httpx 引擎——引擎实现留在 API 层会让 services 反过来 import API
（循环导入）。执行引擎归 services、API 只管参数校验与编排，与 exec_engine 等
其他执行器同构。

分工：装了 locust 走 locust（见 locust_runner 模块头的 gevent 取证），本模块是
**没装 locust / 子进程失败**时的降级路——每用户一个线程、一个 httpx.Client。
两条路的指标汇总共用 `locust_runner.summarize`，避免换引擎数字口径漂移。
"""
from __future__ import annotations

import json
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

    `httpx.Client()` 每构造一次就重建一遍 SSL 上下文（要读 CA bundle），本机实测
    **550~740ms 一个**，而且跟目标是不是 https 无关。压测里每个用户一个 client，
    50 并发就是 50 次、30 多秒——全落在测量窗口里面：目标侧根本看不到配置的并发数，
    TPS 也被吃掉一大截。传一个预建好的上下文进去后同样的构造是 1.6ms。
    （实测取证：4 个用户 × 1 秒的压测里总请求数只有 2，目标侧在飞峰值恒为 1。）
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
    :param spawn_rate: 每秒启动的用户数——与 locust 同义：第 i 个用户在 i/spawn_rate
        秒时才入场，且总时长仍从起点算（加压期算在里面）。旧实现完全无视这个字段，
        界面上的「每秒启动」是个死配置。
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
    # started_users 只增不减（累计入场人数），ramp-down 时它不是在场并发。
    # live_users 才是此刻真正在跑的 worker 数，逐秒高水位落进 users_measured，
    # 终态 timeline 拿它画图而不是拿理想阶梯推算。
    live_users = 0
    _users_lock = threading.Lock()
    users_measured: dict[int, int] = {}
    ssl_ctx = _shared_ssl_context()  # 首次构建约 700ms，必须在计时开始前付掉
    # 阶梯模式：deadline 用段表总长（阶梯总长可以远超遗留 duration_sec 字段）
    deadline = time.time() + effective_duration(stages, duration_sec)
    rate = max(1, min(spawn_rate, users))
    stopped = stop_event.is_set if stop_event is not None else (lambda: False)
    # 目标 RPS 均摊到每用户：每请求后睡 1/(rps/并发数) 秒（与 locust constant_throughput
    # 同语义）。入睡也要看 stop_event——叫停后别让人白睡。
    # 分母用 exec_users（见下）而不是 users：阶梯下真正在跑的就是 exec_users 个 worker，
    # 拿小的分母会把每人的间隔算短，整体超出目标 RPS。
    rows = dataset_rows or []
    # 阶梯模式：沿段表以 0.2s 步进扫描并发曲线，第 i 个"并发名额"首次出现即 worker i
    # 的入场时刻，名额消失（ramp-down）即退场时刻。简单模式：入场 = idx/spawn_rate（旧口径），无退场。
    segs = schedule_from(stages, fallback_users=users, fallback_duration=duration_sec)
    stepping = bool(stages)
    total = schedule_total(segs)
    entry_exit: list[tuple[float, float | None]] = []
    # 阶梯模式下的并发上限是**段表峰值**，不是遗留的 users 字段——后者是非阶梯
    # 模式的配置，开了阶梯后真实目标全在段表里。旧实现拿 users 既当席位上限又当
    # 线程池容量，于是「users=10 + 段表峰值 50」在本引擎上永远只压 10；locust 那条
    # 走段表目标能压到 50——同一份配置换个引擎数字对不上，降级就成了静默缩水。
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

    # 前置 worker 池：仅当有 target 要求 per_request 时才建。名字叫 pre_pool 而不是
    # pool，是因为下面的 ThreadPoolExecutor 已占用 pool 这个局部名。
    # 本引擎是线程模型（非 asyncio），池的阻塞 readline 不会卡住事件循环。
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
            # 一个 worker（虚拟用户）一份变量上下文；httpx 的重定向/cookie 由 Client 自动管
            # 项目全局变量打底，数据行同名键覆盖（行是这个用户的专属身份）
            _row = rows[idx % len(rows)] if rows else None
            ctx = perf_scenario.UserContext({**(base_vars or {}), **(_row or {})})
            # 接口级前置脚本：只跑 pre_mode=on_start 的（默认），每个虚拟用户启动时一次。
            # 失败 → 该用户此后的所有请求直接标错（前置没过，压目标毫无意义）；
            # 变量（如 token）并进 ctx，后续请求渲染自动可用。
            # pre_mode=per_request 的 target 在下面每次发请求前单独跑。
            pre_error = ctx.run_preconditions(targets, pre_pool)
            with httpx.Client(timeout=10, trust_env=False, verify=ssl_ctx) as client:
                i = 0
                while time.time() < my_deadline and not stopped():
                    # 每请求渲染（用户变量+内置函数）；与 locust 子进程走同一处 render_target。
                    # name 用原始 method+url（不用渲染后的 url，否则 ${$uuid} 会把统计打散）；
                    # 与 locust 的 name 同格式，per_api 逐接口明细两条引擎口径一致。
                    raw = targets[i % len(targets)]
                    i += 1
                    # per_request 前置：必须在 render_target **之前**跑，脚本刚产出的
                    # captcha_code 这类变量才能被本次请求的 ${var} 渲染到。
                    per_req_err = ctx.run_precondition_for(raw, pre_pool)
                    cache: dict[str, str] = {}
                    t = locust_runner.render_target(raw, ctx.variables, cache)
                    name = f"{raw.get('method', '')} {raw.get('url', '')}".strip()
                    t0 = time.time()
                    ok = False
                    # 本次请求的 per_request 失败优先（更具体），其次是用户级 on_start 失败。
                    # 两者的差别：on_start 失败报销该用户整场，per_request 失败只算这一次
                    # （验证码偶尔识别不出是常态，不该搞死这个虚拟用户后续所有请求）。
                    err: str | None = per_req_err or pre_error
                    status_code = None
                    body: Any = ""
                    if err:
                        # 前置失败不真发请求（发了也全 4xx，只会污染指标），
                        # 直接按失败采样。on_start 失败时再睡一小拍避免空转热循环；
                        # per_request 失败不睡——它本身已经花了取图+OCR 的真实耗时。
                        samples.append({
                            "rt": 0, "ok": False, "ts": time.time(), "name": name, "err": err,
                        })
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
                            cap=perf_scenario.REQUEST_SAMPLES_CAP,
                        )
                    except Exception as exc:  # noqa: BLE001  连接失败也是一次有效样本
                        duration_ms = int((time.time() - t0) * 1000)
                        err = f"连接失败: {type(exc).__name__}: {exc}"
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
                    if per_user_interval and not stopped():
                        time.sleep(per_user_interval)
        finally:
            # 无论正常到点、被叫停还是抛异常，退场都要记账——漏减就等于并发虚高。
            with _users_lock:
                live_users -= 1

    t_start = time.time()
    # 传 stages：不传的话实时 tick 的并发列会回退到简单模式的 (sec+1)*rate 公式，
    # 与本引擎实际按 entry_exit 时刻表上人的曲线对不上（locust 那条一直传）。
    # 传 users_measured 同一个 dict：实时图与终态图同源，不会在爬坡段差一拍。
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
        # 线程数 = exec_users（阶梯取段表峰值，非阶梯就是 users）：少一个线程就是少
        # 一个并发席位，entry_exit 算得再对也没人去坐。
        with concurrent.futures.ThreadPoolExecutor(max_workers=exec_users) as pool:
            futures = [pool.submit(worker, i) for i in range(exec_users)]
            concurrent.futures.wait(futures)
    finally:
        done_evt.set()
        # 等采样线程真的收手（它 0.5s 一圈），否则 users_measured 可能在 summarize
        # 读它的同时还在被写。daemon 线程不 join 也不会挂住进程，但数据会抄到半截。
        ticker.join(timeout=1.5)
        # 前置 worker 池随本轮压测回收（None = 本轮没有 per_request 前置，不必回收）
        if pre_pool is not None:
            pre_pool.close()

    return locust_runner.summarize(
        samples,
        elapsed=max(time.time() - t_start, 0.001),
        users=users,
        peak_users=started_users,
        spawn_rate=spawn_rate,
        duration_sec=duration_sec,
        engine="httpx",
        start_ts=t_start,
        request_samples=requests,
        # 这两个之前漏了：不传 stages，终态 timeline 在阶梯模式下会按简单模式的
        # (sec+1)*spawn_rate 公式画并发，与段表完全无关（locust 那条一直传）。
        stages=stages,
        users_measured=users_measured,
    )
