"""性能压测的 httpx 降级路径 + 「探测不许 import」这条不变量。

分工：真机门禁 `scripts/e2e_perf_run.py` 走的是 locust 那条路（本机装了 locust），
因此 httpx 降级实现只能在这里被覆盖——两条路各占一半，谁都别以为对方帮自己测了。

最要紧的一条是 `test_locust_available_does_not_import_locust`：
`import locust` 会执行 `gevent.monkey.patch_all()`，在多线程进程（uvicorn 必然是）里
死锁在 `importlib._bootstrap._lock_unlock_module`，症状是点一次「开始压测」整个后端
不再响应任何接口。所以 `locust_available()` 只许 `find_spec`。
"""
from __future__ import annotations

import json
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import httpx
import pytest

pytestmark = pytest.mark.real_machine

from app.services import locust_runner
from app.services.perf_httpx import _httpx_kwargs, _run_load, _shared_ssl_context


class _Echo(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    received: list[dict] = []
    inflight = 0
    peak_inflight = 0
    # 人为响应延迟：并发要能被观测到，目标就得"握得住"请求。零延迟的本机回声服务
    # 快到请求几乎不重叠，量到的在飞峰值恒为 1（实测满加压那次也是 1），
    # 那样的判据两边都是 1，永远分不出加压节奏有没有生效。
    delay = 0.0
    lock = threading.Lock()

    def _reply(self) -> None:
        length = int(self.headers.get("Content-Length") or 0)
        raw = self.rfile.read(length) if length else b""
        with _Echo.lock:
            _Echo.inflight += 1
            # 目标侧量到的「同时在飞的请求数」：这是并发的独立证据，
            # 比信客户端自报的 started_users 强，也比比吞吐可靠（本机回声服务
            # 加 GIL 就是瓶颈，4 个线程的总请求数可能还不如 1 个线程）。
            _Echo.peak_inflight = max(_Echo.peak_inflight, _Echo.inflight)
            _Echo.received.append(
                {
                    "method": self.command,
                    "path": self.path,
                    "header": self.headers.get("X-Prism-Perf"),
                    "body": raw.decode("utf-8", "replace"),
                }
            )
        try:
            if _Echo.delay:
                time.sleep(_Echo.delay)  # 睡在 in-flight 计数里面，峰值才量得到
            payload = b"{}"
            self.send_response(200)
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)
        finally:
            with _Echo.lock:
                _Echo.inflight -= 1

    do_GET = do_POST = _reply

    def log_message(self, *a) -> None:
        pass


@pytest.fixture()
def echo():
    """本机回声服务：压测必须有个真目标，mock 掉 httpx 就等于没测发出去的字节。"""
    _Echo.received = []
    _Echo.inflight = _Echo.peak_inflight = 0
    _Echo.delay = 0.0  # 每个用例自己按需调，别让延迟漏到下一个用例
    srv = ThreadingHTTPServer(("127.0.0.1", 0), _Echo)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        yield f"http://127.0.0.1:{srv.server_port}"
    finally:
        _Echo.delay = 0.0
        srv.shutdown()
        srv.server_close()


def _reset_echo() -> None:
    with _Echo.lock:
        _Echo.received = []
        _Echo.inflight = 0
        _Echo.peak_inflight = 0


def test_locust_available_does_not_import_locust():
    """探测只许 find_spec：import 会 monkey patch 本进程并在多线程下死锁。"""
    sys.modules.pop("locust", None)
    available = locust_runner.locust_available()
    # 正向对照：本机确实装着 locust（否则"没被 import"是白拿的，什么都没量到）
    assert available is True, "locust 没装，这条不变量此刻测不出东西"
    assert "locust" not in sys.modules, "locust_available() 真的 import 了 locust"
    from gevent import monkey  # gevent 是 locust 的依赖，装了 locust 就有

    assert not monkey.is_module_patched("threading"), "进程被 monkey patch 了"
    assert not monkey.is_module_patched("socket"), "进程被 monkey patch 了"


def test_httpx_fallback_sends_headers_params_and_body(echo):
    """接口资产的 headers / params / body 要真发出去（旧实现只发 method+url）。"""
    targets = [
        {
            "method": "GET",
            "url": f"{echo}/ping",
            "headers": {},
            "params": {"probe": "prism"},
            "body_kind": "none",
            "body": None,
        },
        {
            "method": "POST",
            "url": f"{echo}/echo",
            "headers": {"X-Prism-Perf": "unit"},
            "params": {},
            "body_kind": "json",
            "body": {"from": "unit"},
        },
    ]
    metrics = _run_load(targets, users=2, duration_sec=1, spawn_rate=2)

    assert metrics["engine"] == "httpx"
    assert metrics["total"] > 0
    assert metrics["error_rate"] == 0
    with _Echo.lock:
        got = list(_Echo.received)
    assert any(r["method"] == "GET" and "probe=prism" in r["path"] for r in got)
    posts = [r for r in got if r["method"] == "POST"]
    assert posts, "多接口线程组没轮转到第二个接口"
    assert posts[0]["header"] == "unit"
    assert json.loads(posts[0]["body"]) == {"from": "unit"}
    # 目标侧独立计数与引擎自报的 total 对账（引擎自报的数不能自己证自己）
    assert abs(len(got) - metrics["total"]) <= 2


def test_render_target_renders_builtins_per_request():
    """内置函数渲染：captcha 与 uuid 同请求同值、跨请求不同、用户变量不动。

    这是"压登录接口"能不能用的命门——不渲染的话每个请求发同一个 ${$uuid} 字面量，
    captcha 校验必挂，压出来是错误路径。两条引擎都走 render_target，钉它即钉了两条。
    """
    tpl = {
        "method": "POST",
        "url": "http://x/login",
        "headers": {"X-Trace": "${$uuid}"},
        "params": {},
        "body_kind": "json",
        "body": {"captcha": "TruckWeight@${$uuid}", "uuid": "${$uuid}", "name": "wlh"},
    }
    r1 = locust_runner.render_target(tpl)
    # 同一请求内：captcha 里的 uuid 必须 == uuid 字段（关联字段要对得上，§5.34）
    assert r1["body"]["uuid"] and r1["body"]["uuid"] in r1["body"]["captcha"]
    assert "${$uuid}" not in r1["body"]["captcha"]
    assert "${$uuid}" not in r1["body"]["uuid"]
    assert r1["body"]["name"] == "wlh"  # 非内置的字面量不动
    # 请求之间 uuid 不同（每次一个新 cache）
    r2 = locust_runner.render_target(tpl)
    assert r1["body"]["uuid"] != r2["body"]["uuid"]
    # 原模板不被就地改写（存的是模板，渲染只作用在副本上）
    assert tpl["body"]["uuid"] == "${$uuid}"
    # 用户变量（一个 $）不渲染、原样保留：压测没有用例上下文
    ru = locust_runner.render_target({**tpl, "body": {"u": "${username}"}})
    assert ru["body"]["u"] == "${username}"


def test_httpx_fallback_renders_uuid_into_the_wire(echo):
    """走完整 _run_load：目标侧收到的必须是**真 uuid**，不是字面量 ${$uuid}。

    render_target 的单测证了函数本身，这条证它真接进了发请求的循环（回归防护：
    哪天有人把 targets[i] 直接发出去、绕开渲染，这里会红）。
    """
    _reset_echo()
    targets = [{
        "method": "POST",
        "url": f"{echo}/login",
        "headers": {},
        "params": {},
        "body_kind": "json",
        "body": {"captcha": "TruckWeight@${$uuid}", "uuid": "${$uuid}"},
    }]
    _run_load(targets, users=2, duration_sec=1, spawn_rate=2)
    with _Echo.lock:
        bodies = [json.loads(r["body"]) for r in _Echo.received if r["body"]]
    assert bodies, "目标侧一个请求都没收到"
    seen = set()
    for b in bodies:
        assert "${$uuid}" not in b["uuid"], "字面量原样发出去了，渲染没接进循环"
        assert b["uuid"] in b["captcha"], "同一请求内 captcha/uuid 没对上"
        seen.add(b["uuid"])
    # 多个请求各自唯一（不是构造 target 时渲染一次、所有请求共用一个 uuid）
    assert len(seen) >= 2, f"{len(bodies)} 个请求只有 {len(seen)} 个不同 uuid，像是只渲染了一次"


def test_httpx_fallback_ramp_is_not_a_dead_config(echo):
    """`每秒启动` 必须真影响入场节奏：旧实现完全无视这个字段。

    users=4 / spawn_rate=1 → 第 2 个用户要到第 1 秒才入场，1 秒的压测里只可能起 1 个。
    判据取**目标侧量到的在飞峰值**，不取吞吐：本机回声服务加 GIL 就是瓶颈，
    4 个线程的总请求数完全可能不如 1 个线程（实测 228 vs 242），拿吞吐当判据会假红。
    在飞峰值又要求目标"握得住"请求，所以这里给回声服务加 200ms 延迟——零延迟时
    请求几乎不重叠，满加压那次量到的峰值也是 1，两边一样就什么都没判（实测踩过）。
    """
    _Echo.delay = 0.2
    targets = [{"method": "GET", "url": f"{echo}/ping", "headers": {}, "params": {},
                "body_kind": "none", "body": None}]

    _reset_echo()
    slow = _run_load(targets, users=4, duration_sec=1, spawn_rate=1)
    slow_peak = _Echo.peak_inflight
    assert slow["concurrency"] == 1, "加压节奏没生效，4 个用户一拥而上"
    assert slow["configured_users"] == 4
    assert slow["ramp_sec"] == 4
    assert slow["ramp_incomplete"] is True, "加压 4s > 持续 1s，必须标出没到满并发"
    assert slow_peak == 1, f"目标侧同时看到 {slow_peak} 个在飞请求，说明加压闸门没关住"

    _reset_echo()
    fast = _run_load(targets, users=4, duration_sec=1, spawn_rate=4)
    fast_peak = _Echo.peak_inflight
    assert fast["concurrency"] == 4
    assert fast["ramp_incomplete"] is False
    # 正向对照：同一个目标、同样 1 秒，满加压那次目标侧确实同时看到 4 个在飞请求。
    # 没有这条，slow_peak==1 可能只是"这个目标根本压不出并发"，什么都没证明。
    assert fast_peak == 4, f"满加压那次目标侧在飞峰值只有 {fast_peak}，并发没真起来"


def test_summarize_reports_peak_not_configured():
    """`并发量` 报真起来的并发，不是配置值——报配置值就是谎报。"""
    samples = [{"rt": 10.0, "ok": True}, {"rt": 30.0, "ok": False}]
    m = locust_runner.summarize(
        samples, elapsed=2.0, users=50, peak_users=3, spawn_rate=1,
        duration_sec=5, engine="locust",
    )
    assert m["concurrency"] == 3
    assert m["configured_users"] == 50
    assert m["ramp_sec"] == 50.0 and m["ramp_incomplete"] is True
    assert m["total"] == 2 and m["errors"] == 1 and m["error_rate"] == 50.0
    assert m["tps"] == 1.0
    assert m["avg_rt_ms"] == 20.0 and m["min_ms"] == 10.0 and m["max_ms"] == 30.0
    # 空样本不能炸，也不能把 CPU 编一个数出来
    empty = locust_runner.summarize(
        [], elapsed=1.0, users=1, peak_users=0, spawn_rate=1, duration_sec=1, engine="httpx",
    )
    assert empty["total"] == 0 and empty["avg_rt_ms"] == 0 and empty["cpu_used"] is None


def test_client_setup_does_not_eat_the_load_window():
    """每个用户一个 httpx.Client，构造成本必须在测量窗口外付掉。

    `httpx.Client()` 每次都重建 SSL 上下文（读 CA bundle），本机实测 550~740ms 一个，
    与目标是不是 https 无关。压测里 50 并发就是 50 次，全落在窗口里面：4 个用户 ×
    1 秒实测只发出去 2 个请求、目标侧在飞峰值恒为 1。判据用**正向对照**：
    共享上下文建 4 个 client 要比不共享建 1 个还快。
    """
    ctx = _shared_ssl_context()
    assert _shared_ssl_context() is ctx, "上下文没缓存，等于没修"

    t0 = time.time()
    for _ in range(4):
        httpx.Client(timeout=10, trust_env=False, verify=ctx).close()
    shared = time.time() - t0
    t0 = time.time()
    httpx.Client(timeout=10, trust_env=False).close()  # 对照：默认那种，自己建上下文
    lone = time.time() - t0
    assert shared < lone, f"共享上下文建 4 个 {shared*1000:.0f}ms 不比独建 1 个 {lone*1000:.0f}ms 快"


def test_httpx_kwargs_maps_body_kinds():
    """body_kind → httpx 关键字（口径见 app.core.body）。"""
    assert _httpx_kwargs({"body_kind": "none", "body": None}) == {}
    assert _httpx_kwargs({"body_kind": "json", "body": {"a": 1}}) == {"json": {"a": 1}}
    assert _httpx_kwargs({"body_kind": "data", "body": {"a": "1"}}) == {"data": {"a": "1"}}
    assert _httpx_kwargs({"body_kind": "content", "body": "<x/>"}) == {"content": b"<x/>"}
    # 空的 headers/params 不该塞进关键字里
    assert _httpx_kwargs({"headers": {}, "params": {}, "body_kind": "none"}) == {}
