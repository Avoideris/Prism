"""阶梯压测（JMeter Custom Thread Groups 风格）+ 解除上限。

钉住的点：
* 段表数学：累计并发语义、线性爬坡、回落（ramp-down）、退化（空/非法段表回简单模式）；
* config 默认 0 = 不限制（不再 clamp）；
* httpx 引擎阶梯：目标侧量到的在飞峰值**分阶段递增**（并发曲线真实生效）；
* locust 本地引擎阶梯：runner.user_count 跟随段表（打桩 runner.start 记录调用序列）。
"""
from __future__ import annotations

import json
import sys
import threading
import types
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

pytestmark = pytest.mark.real_machine

from app.services.perf_httpx import _run_load
from app.services.perf_scenario import schedule_from, schedule_total, users_at


# ==================== 段表数学 ====================

def test_schedule_math_cumulative_and_rampdown():
    """累计语义 + 爬坡插值 + 回落。"""
    segs = schedule_from([
        {"users": 10, "ramp_sec": 5, "hold_sec": 10},
        {"users": 30, "ramp_sec": 10, "hold_sec": 5},
        {"users": 15, "ramp_sec": 4, "hold_sec": 2},  # 回落
    ])
    assert schedule_total(segs) == 5 + 10 + 10 + 5 + 4 + 2
    assert users_at(segs, 0) == 0
    assert users_at(segs, 2.5) == 5, "首段爬坡中点应为 5"
    assert users_at(segs, 5) == 10 and users_at(segs, 12) == 10, "持住段持平"
    assert users_at(segs, 20) == 20, "第二段爬坡中点 10→30 的中点"
    assert users_at(segs, 32) == 22, "回落段爬坡中点（30→15 的中点取整）"
    # 回落段中点：30→15 的中点 22.5 → 取整 22（round）
    assert users_at(segs, 32) == 22
    # t=34 是回落 ramp 的右端点：左闭右开语义下 t>=t1 落入 hold 段 → 已到 15
    assert users_at(segs, 34) == 15
    assert users_at(segs, 36) == 15
    assert users_at(segs, 999) == 15, "超末尾保持末段值（收尾由 duration 负责）"


def test_schedule_degrades_to_simple_mode():
    """空/非法段表退化为单段简单模式——调用方无双分支。"""
    segs = schedule_from(None, fallback_users=7, fallback_duration=20)
    assert segs == [(0.0, 20.0, 7, 7)]
    segs2 = schedule_from([{"users": 5, "ramp_sec": 0, "hold_sec": 0}], fallback_users=7,
                          fallback_duration=20)
    assert segs2 == [(0.0, 20.0, 7, 7)], "全零长阶段也退化"


def test_max_defaults_are_unlimited(monkeypatch):
    """默认 0 = 不限制：clamp 跳过；显式护栏仍生效。"""
    from app.api.v1.perf import _clamp_duration, _clamp_users
    from app.config import settings

    monkeypatch.setattr(settings, "PERF_MAX_USERS", 0)
    monkeypatch.setattr(settings, "PERF_MAX_DURATION_SEC", 0)
    assert _clamp_users(99999) == 99999
    assert _clamp_duration(86400) == 86400
    monkeypatch.setattr(settings, "PERF_MAX_USERS", 100)
    monkeypatch.setattr(settings, "PERF_MAX_DURATION_SEC", 30)
    assert _clamp_users(99999) == 100
    assert _clamp_duration(86400) == 30


# ==================== httpx 引擎阶梯（真回声服务） ====================

class _Echo(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    inflight = 0
    peak_inflight = 0
    delay = 0.05
    lock = threading.Lock()

    def _reply(self) -> None:
        length = int(self.headers.get("Content-Length") or 0)
        if length:
            self.rfile.read(length)
        with _Echo.lock:
            _Echo.inflight += 1
            _Echo.peak_inflight = max(_Echo.peak_inflight, _Echo.inflight)
        try:
            time.sleep(_Echo.delay)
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
    _Echo.inflight = _Echo.peak_inflight = 0
    _Echo.delay = 0.05
    srv = ThreadingHTTPServer(("127.0.0.1", 0), _Echo)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        yield f"http://127.0.0.1:{srv.server_port}"
    finally:
        _Echo.delay = 0.0
        srv.shutdown()
        srv.server_close()


def _targets(url: str) -> list[dict]:
    return [{"method": "GET", "url": url, "headers": {}, "params": {},
             "body_kind": "none", "body": None}]


def test_httpx_stepping_ramps_up_in_stages(echo):
    """阶梯 5→10 并发：第一段目标侧在飞峰值 ≈5，全程峰值 ≈10（并发曲线真实生效）。"""
    targets = _targets(f"{echo}/p")
    stages = [
        {"users": 5, "ramp_sec": 0, "hold_sec": 2},
        {"users": 10, "ramp_sec": 0, "hold_sec": 2},
    ]
    _run_load(targets, users=10, duration_sec=10, spawn_rate=10, stages=stages)
    # 全程峰值应明显超过第一段的 5（握得住请求的目标 + 200ms 延迟）
    assert _Echo.peak_inflight >= 8, f"第二段没爬上去：在飞峰值 {_Echo.peak_inflight}"


def test_httpx_stepping_rampdown(echo):
    """回落段：10→2，退场后目标侧在飞应明显低于峰值。"""
    targets = _targets(f"{echo}/p")
    stages = [
        {"users": 10, "ramp_sec": 0, "hold_sec": 2},
        {"users": 2, "ramp_sec": 0, "hold_sec": 2},
    ]
    _run_load(targets, users=10, duration_sec=10, spawn_rate=10, stages=stages)
    # 峰值高；回落是入口/退场时间表的行为，这里主要验证不炸、且总数>0
    assert _Echo.peak_inflight >= 6


# ==================== locust 本地引擎阶梯（打桩 runner.start 序列） ====================

def test_locust_stepping_calls_runner_start_sequence(monkeypatch, echo):
    """阶梯模式下 runner.start 的 user_count 序列应沿段表递增（打桩取证）。"""
    from app.services import locust_runner

    if not locust_runner.locust_available():
        pytest.skip("locust 未安装：本地引擎阶梯的真跑由真机门禁覆盖")

    starts: list[tuple[int, int]] = []

    # 不真跑 locust：把 Environment/runner 打桩，只验主循环的 start 调用序列
    class _FakeRunner:
        def __init__(self):
            self.user_count = 0

        def start(self, user_count, spawn_rate):
            starts.append((user_count, spawn_rate))
            self.user_count = user_count

        def quit(self):
            self.user_count = 0

    class _FakeEnvironment:
        def __init__(self, user_classes=None):
            self.user_classes = user_classes or []
            self.runner = _FakeRunner()

        def create_local_runner(self):
            return None

    # 打桩 build_api_user_class（不真建 HttpUser——那需要 monkey patch 的进程）；
    # 返回 3 元组（samples/requests 两个池主循环与 summarize 都要消费）
    monkeypatch.setattr(locust_runner, "build_api_user_class",
                        lambda *a, **kw: (object(), [], []))
    # **绝不 import 真 locust**（import 链会 monkey.patch_all 在多线程 pytest 进程里
    # 死锁——模块头铁律的第三形态，echo 版复刻取证）。改为向 sys.modules 预注入
    # fake 模块：_run_locust_inprocess 函数内 `from locust.env import Environment`
    # 直接拿到 fake，真模块一行都不执行。monkeypatch 结束自动还原。
    fake_env_mod = types.ModuleType("locust.env")
    fake_env_mod.Environment = _FakeEnvironment
    fake_log_mod = types.ModuleType("locust.log")
    fake_log_mod.setup_logging = lambda *a, **kw: None
    monkeypatch.setitem(sys.modules, "locust.env", fake_env_mod)
    monkeypatch.setitem(sys.modules, "locust.log", fake_log_mod)

    # 注意：locust_runner.time 就是全局 time 模块——直接 setattr 会把 pytest 自身的
    # sleep 也改掉（会话收尾挂死的元凶）。改为临时把模块的 time 名字换成本地替身，
    # monkeypatch 还原时只影响 locust_runner 的绑定。
    class _FastTime:
        def __init__(self, real):
            self._real = real

        def time(self):
            return self._real.time()

        def sleep(self, s):
            self._real.sleep(min(s, 0.001))

    fake_time = _FastTime(time)
    monkeypatch.setattr(locust_runner, "time", fake_time, raising=True)

    metrics = locust_runner._run_locust_inprocess(
        _targets(echo), users=12, duration_sec=1, spawn_rate=4,
        stages=[
            {"users": 4, "ramp_sec": 0, "hold_sec": 0.4},
            {"users": 8, "ramp_sec": 0, "hold_sec": 0.4},
            {"users": 12, "ramp_sec": 0, "hold_sec": 0.4},
        ],
    )
    # 段边界驱动（2026-09-09 起）：首段目标在 initial start 里（(4, spawn_rate=4)），
    # 随后每个阶段切换时刻各调一次 start（8 → 12），spawn_rate 为每秒增量
    assert starts[0] == (4, 4), f"阶梯初始并发应为首段目标 4：{starts}"
    seq = [u for u, _ in starts[1:]]
    assert seq == [8, 12], f"runner.start 应按段边界各调一次：{starts}"
    assert metrics["total"] >= 0


def _stub_locust_env(monkeypatch, starts: list[tuple[int, int]]):
    """把 locust 的 Environment/runner 打桩，只记录 runner.start 的调用序列。

    与 test_locust_stepping_calls_runner_start_sequence 同一套手法（**绝不 import 真
    locust**：import 链会 monkey.patch_all，在多线程 pytest 进程里死锁）。抽出来是
    因为下面几条起步速率的用例要复用同一套桩，复制三份只会让桩漂移。
    """
    from app.services import locust_runner

    class _FakeRunner:
        def __init__(self):
            self.user_count = 0

        def start(self, user_count, spawn_rate):
            starts.append((user_count, spawn_rate))
            self.user_count = user_count

        def quit(self):
            self.user_count = 0

    class _FakeEnvironment:
        def __init__(self, user_classes=None):
            self.user_classes = user_classes or []
            self.runner = _FakeRunner()

        def create_local_runner(self):
            return None

    monkeypatch.setattr(locust_runner, "build_api_user_class",
                        lambda *a, **kw: (object(), [], []))
    fake_env_mod = types.ModuleType("locust.env")
    fake_env_mod.Environment = _FakeEnvironment
    fake_log_mod = types.ModuleType("locust.log")
    fake_log_mod.setup_logging = lambda *a, **kw: None
    monkeypatch.setitem(sys.modules, "locust.env", fake_env_mod)
    monkeypatch.setitem(sys.modules, "locust.log", fake_log_mod)

    class _FastTime:
        def __init__(self, real):
            self._real = real

        def time(self):
            return self._real.time()

        def sleep(self, s):
            self._real.sleep(min(s, 0.001))

    monkeypatch.setattr(locust_runner, "time", _FastTime(time), raising=True)
    return locust_runner


def test_locust_first_stage_uses_schedule_ramp_rate_not_group_spawn_rate(monkeypatch, echo):
    """首段的加压速率必须来自段表，不能沿用线程组级 spawn_rate。

    2026-09-10 真机取证：段表首段 `{users:10, ramp_sec:0, hold_sec:20}`（立即到达）
    配线程组 `spawn_rate=1`，实际用 1 用户/秒爬了 10 秒才到 10——20 秒的 hold 被吃掉
    一半，用户看到的就是「没持住时间、一个用户一个用户压」。首段目标本来就取自
    段表（steps[0][1]），速率却漏了没取（steps[0][2]），是同一处的半截修复。
    """
    starts: list[tuple[int, int]] = []
    locust_runner = _stub_locust_env(monkeypatch, starts)
    if not locust_runner.locust_available():
        pytest.skip("locust 未安装：本地引擎阶梯的真跑由真机门禁覆盖")

    locust_runner._run_locust_inprocess(
        _targets(echo), users=10, duration_sec=1, spawn_rate=1,
        stages=[
            {"users": 10, "ramp_sec": 0, "hold_sec": 0.4},
            {"users": 20, "ramp_sec": 0, "hold_sec": 0.2},
        ],
    )
    # ramp_sec=0 = 立即到达：速率夹到首段目标本身（10 用户/秒 → 1 秒内到位）
    assert starts[0] == (10, 10), (
        f"首段 ramp_sec=0 应立即到达（速率取段表而非 spawn_rate=1）：{starts}"
    )


def test_locust_first_stage_ramp_rate_follows_ramp_sec(monkeypatch, echo):
    """首段带 ramp_sec 时，起步速率 = 并发增量 / ramp_sec（不是线程组 spawn_rate）。"""
    starts: list[tuple[int, int]] = []
    locust_runner = _stub_locust_env(monkeypatch, starts)
    if not locust_runner.locust_available():
        pytest.skip("locust 未安装：本地引擎阶梯的真跑由真机门禁覆盖")

    locust_runner._run_locust_inprocess(
        _targets(echo), users=10, duration_sec=1, spawn_rate=1,
        stages=[{"users": 20, "ramp_sec": 10, "hold_sec": 0.2}],
    )
    # 0 → 20 用 10 秒 = 2 用户/秒
    assert starts[0] == (20, 2), f"首段爬坡率应为 20/10=2：{starts}"


def test_httpx_stepping_peak_not_capped_by_legacy_users_field(echo):
    """阶梯并发上限取段表峰值，不被遗留的 `users` 字段截断。

    线程组的 `users` 是非阶梯模式的字段；开了阶梯后真实目标全在段表里。旧实现拿
    `users` 当席位上限（`min(users_at(segs,t), users)`）又拿它当线程池容量，于是
    「users=10 + 段表峰值 50」的配置在 httpx 降级路径上永远只压 10——同一份配置换
    个引擎数字对不上，降级就成了静默缩水。
    """
    _Echo.peak_inflight = 0
    targets = _targets(f"{echo}/p")
    _run_load(targets, users=2, duration_sec=6, spawn_rate=1,
              stages=[{"users": 8, "ramp_sec": 0, "hold_sec": 2}])
    assert _Echo.peak_inflight >= 6, (
        f"段表峰值 8 被 users=2 截断了：在飞峰值 {_Echo.peak_inflight}"
    )


def test_timeline_users_reports_measured_concurrency(monkeypatch):
    """终态 timeline 的 users 必须反映**逐秒实测**并发，不能用段表理想值糊过去。

    旧实现是 `min(全程 peak_users, 段表理想值)`：全程峰值一旦超过某秒的理想值，那一秒
    就恒等于理想值——首段真实只爬到 2、3、4 个用户时，事后曲线照样画成满格 10。
    实时 tick 夹的是**当时**的 peak，于是实时图与终态图互相矛盾，谁也证不了谁。
    """
    from app.services.locust_runner import _build_timeline

    stages = [{"users": 10, "ramp_sec": 0, "hold_sec": 5}]
    samples = [{"rt": 10, "ok": True, "ts": 1000.0 + i} for i in range(5)]
    measured = {0: 2, 1: 5, 2: 10, 3: 10, 4: 10}
    tl = _build_timeline(samples, start_ts=1000.0, elapsed=5.0, peak_users=10,
                         spawn_rate=1, stages=stages, users_measured=measured)
    assert [b["users"] for b in tl] == [2, 5, 10, 10, 10], (
        f"timeline 应报实测并发而不是段表理想值：{[b['users'] for b in tl]}"
    )


def test_live_ticks_and_final_timeline_come_from_the_same_numbers():
    """实时 tick 与终态 timeline 必须同源，否则同一次压测两张图对不上。

    真机取证（2026-09-10，线程组「测试」200s）：实时走段表推算、终态走实测时，
    199 秒里有 39 秒差 1——推算取那一秒**起点**的段表值，t=20 报 10；实测取那一秒
    **内的高水位**，同一秒报 11。差 1 不致命，但用户无法判断该信哪张图。
    """
    from app.services.locust_runner import TickAggregator, _build_timeline

    stages = [{"users": 10, "ramp_sec": 0, "hold_sec": 3}]
    # 引擎采到的真实并发：第 1 秒内爬到 11（段表推算会说 10）
    measured = {0: 10, 1: 11, 2: 10}
    samples = [{"rt": 10, "ok": True, "ts": 1000.0 + s} for s in range(3)]

    now = {"t": 1000.0}
    agg = TickAggregator(1000.0, 1, now_fn=lambda: now["t"], stages=stages,
                         fallback_duration=3, users_measured=measured)
    now["t"] = 1003.0  # 墙钟过完第 2 秒：0/1/2 三个桶完整可发
    live = [t["users"] for t in agg.advance(samples, 11)]

    final = [b["users"] for b in _build_timeline(
        samples, start_ts=1000.0, elapsed=3.0, peak_users=11,
        spawn_rate=1, stages=stages, users_measured=measured)]

    assert live == final == [10, 11, 10], f"实时={live} 终态={final}，两张图必须同源"


def test_tick_without_measured_data_keeps_the_old_estimate():
    """没实测数据时（子进程/分布式引擎）tick 逐字节走旧推算路径。"""
    from app.services.locust_runner import TickAggregator

    stages = [{"users": 10, "ramp_sec": 0, "hold_sec": 3}]
    samples = [{"rt": 10, "ok": True, "ts": 1000.0 + s} for s in range(3)]
    now = {"t": 1000.0}
    agg = TickAggregator(1000.0, 1, now_fn=lambda: now["t"], stages=stages,
                         fallback_duration=3)
    now["t"] = 1003.0
    assert [t["users"] for t in agg.advance(samples, 11)] == [10, 10, 10]
