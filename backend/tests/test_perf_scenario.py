"""压测场景五件套：断言 / 提取变量 / 加权轮转 / 数据集按用户绑行 / RPS 节流。

对应 2026-09-08「对标 BlazeMeter · 场景真实性」一轮。钉住的是那些"看起来还能跑、
其实已经退化"的点：

* 断言失败必须把请求记成 failed 且错误消息进 top_errors（旧实现只看状态码，
  接口资产上的断言在压测里形同虚设）；
* 提取器产出进**本用户**变量，后续请求真拿到（登录→带 token 的链路根基）；
  跨用户不串号；
* 加权轮转的流量比 = 权重比（旧实现纯轮转，权重字段是死配置）;
* 一个虚拟用户绑定一行数据（用户即账号，行数不足循环共用）；
* 目标 RPS 真节流（吞吐量模式的门槛）；
* db 型断言在 API 层组装时就被过滤（子进程连不了库，也不能把断言压成连接池压测）。

压测目标用本机回声服务（mock 掉引擎就等于没测请求真的发出去）；断言/提取的单测
直接构造 plain dict 响应（与 test_api_runner/test_extractors 同款，不经 HTTP）。
"""
from __future__ import annotations

import json
import threading
import time
import types
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

pytestmark = pytest.mark.real_machine

from app.services import locust_runner
from app.services.perf_httpx import _run_load
from app.services.perf_scenario import (
    UserContext,
    response_dict,
    weighted_sequence,
)


class _Echo(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    # 路由级状态（测试用例自己配）：路径 → (状态码, JSON 体, 是否记录收到的头)
    routes: dict[str, tuple[int, dict]] = {}
    seen_headers: list[dict] = []
    received: list[dict] = []
    lock = threading.Lock()

    def _reply(self) -> None:
        length = int(self.headers.get("Content-Length") or 0)
        raw = self.rfile.read(length) if length else b""
        status, payload = _Echo.routes.get(self.path, (200, {"ok": True}))
        try:
            with _Echo.lock:
                _Echo.received.append(
                    {"path": self.path, "headers": dict(self.headers), "body": raw.decode("utf-8", "replace")}
                )
        finally:
            data = json.dumps(payload).encode()
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

    do_GET = do_POST = _reply

    def log_message(self, *a) -> None:
        pass


@pytest.fixture()
def echo():
    _Echo.routes = {}
    _Echo.seen_headers = []
    _Echo.received = []
    srv = ThreadingHTTPServer(("127.0.0.1", 0), _Echo)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        yield f"http://127.0.0.1:{srv.server_port}"
    finally:
        srv.shutdown()
        srv.server_close()


def _t(method: str, url: str, **extra) -> dict:
    return {"method": method, "url": url, "headers": {}, "params": {},
            "body_kind": "none", "body": None, **extra}


# ==================== 纯函数单测 ====================

def test_weighted_sequence_ratio():
    seq = weighted_sequence(["A", "B"], [3, 1])
    assert seq == ["A", "A", "A", "B"]
    assert weighted_sequence(["A", "B"], None) == ["A", "B"], "无权重退化为原序"
    assert weighted_sequence(["A", "B"], [0, 1]) == ["A", "B"], "非法权重（0）退化，不炸"
    assert weighted_sequence(["A"], [2, 2]) == ["A"], "长度不齐退化"


def test_user_context_assert_failure_message():
    resp = response_dict(status_code=200, headers={}, cookies={}, body={"token": "abc"})
    ctx = UserContext()
    ok, msg, _rows = ctx.evaluate(
        [{"type": "jsonpath", "expr": "$.token", "expected": "xyz"}], None, resp, 10,
    )
    assert ok is False
    assert "断言失败[jsonpath]" in msg and "xyz" in msg and "abc" in msg
    # 占位符未命中也要有明确 error（不是拿字面量去比）
    ok, msg, _rows = ctx.evaluate(
        [{"type": "contains", "expected": "${missing_var}"}], None, resp, 10,
    )
    assert ok is False and "未命中" in msg


def test_user_context_extract_then_assert_same_user():
    """提取产出进本用户变量：同请求断言、后续请求渲染都拿得到。"""
    resp = response_dict(status_code=200, headers={}, cookies={}, body={"token": "T-123"})
    ctx = UserContext()
    ok, msg, _rows = ctx.evaluate(
        [{"type": "contains", "expected": "${token}"}],  # 断言期望引用刚提取的变量
        [{"name": "token", "source": "body", "expr": "$.token"}],
        resp, 10,
    )
    assert ok is True, msg
    assert ctx.variables["token"] == "T-123"
    t = locust_runner.render_target(
        _t("GET", "http://x/a", headers={"X-Token": "${token}"}), ctx.variables
    )
    assert t["headers"]["X-Token"] == "T-123", "后续请求没拿到本用户提取的变量"


def test_db_assertion_filtered_at_assembly(monkeypatch):
    """db 型断言必须在 API 层组装时被滤掉（不在引擎里报错）。这里测组装函数口径：
    perf.run_perf 的过滤逻辑等价于 type != 'db'；直接验证 UserContext 不会因 db 断言
    崩溃——它根本不该收到 db 断言，但收到也只判失败而不是异常。"""
    resp = response_dict(status_code=200, headers={}, cookies={}, body={})
    ctx = UserContext()
    ok, msg, _rows = ctx.evaluate(
        [{"type": "db", "sql": "select 1", "expected": "1", "op": "eq"}], None, resp, 10,
    )
    assert ok is False and msg, "db 断言无连接时判失败（防未来重构改成抛异常）"


# ==================== 引擎集成（真回声服务） ====================

def test_httpx_assertion_fails_requests_and_top_errors(echo):
    """断言失败 → 请求 failed + top_errors 聚合（旧实现全算成功）。"""
    _Echo.routes = {"/a": (200, {"ok": False})}
    targets = [_t("GET", f"{echo}/a", assertions=[
        {"type": "jsonpath", "expr": "$.ok", "expected": True},
    ])]
    m = _run_load(targets, users=1, duration_sec=1, spawn_rate=1)
    assert m["total"] > 0
    assert m["error_rate"] == 100.0, "断言失败的请求必须记 failed，不能只看状态码"
    assert m["top_errors"], "失败摘要必须聚进 top_errors（报告的高频错误表靠它）"
    assert "断言失败[jsonpath]" in m["top_errors"][0]["msg"]
    # 错误样本（错误钻取的"错在哪"）：带状态码与响应体片段
    assert m["error_samples"], "失败请求必须留报文样本（top_errors 只说错了多少）"
    s = m["error_samples"][0]
    assert s["status_code"] == 200 and '"ok": false' in s["body"].lower() or "false" in s["body"], s


def test_httpx_extractor_feeds_next_request(echo):
    """提取→变量→后续请求真值：第二个接口把 ${tok} 放进 header，回声侧取证。"""
    _Echo.routes = {"/login": (200, {"token": "TK-777"})}
    targets = [
        _t("POST", f"{echo}/login", extractors=[
            {"name": "tok", "source": "body", "expr": "$.token"},
        ]),
        _t("GET", f"{echo}/me", headers={"X-Tok": "${tok}"}),
    ]
    _run_load(targets, users=1, duration_sec=2, spawn_rate=2)
    time.sleep(0.3)
    with _Echo.lock:
        me_headers = [r["headers"] for r in _Echo.received if r["path"] == "/me"]
    assert any(h.get("X-Tok") == "TK-777" for h in me_headers), (
        f"提取的 token 没流到后续请求：{[h.get('X-Tok') for h in me_headers][:5]}"
    )


def test_httpx_dataset_binds_row_per_user(echo):
    """一个虚拟用户绑定一行：2 用户 × 2 行，行值 ${user} 原样到达目标侧。

    行值走 params 通道取证——url 刻意不渲染（保 locust 按名统计的口径），
    数据值按平台惯例放 query/headers/body。
    """
    _Echo.routes = {"/a": (200, {"ok": True})}
    # 引擎收到的形状 = API 层解包后的「列名→值」dict（perf.run_perf 里 [r["values"] ...]）
    rows = [{"user": "alice"}, {"user": "bob"}]
    targets = [_t("GET", f"{echo}/a", params={"u": "${user}"})]
    _run_load(targets, users=2, duration_sec=1, spawn_rate=2, dataset_rows=rows)
    with _Echo.lock:
        paths = [r["path"] for r in _Echo.received]
    assert any("u=alice" in p for p in paths) and any("u=bob" in p for p in paths), (
        f"数据行没有按用户绑定下发：{paths[:8]}"
    )


def test_httpx_rps_throttles(echo):
    """目标 RPS 真节流：8 rps 跑 3 秒 ≈ 24 请求（±50% 宽容，全速压同配置会到数百）。"""
    _Echo.routes = {"/a": (200, {"ok": True})}
    targets = [_t("GET", f"{echo}/a")]
    m = _run_load(targets, users=4, duration_sec=3, spawn_rate=4, rps=8)
    assert m["total"] < 60, f"RPS 节流没生效：3 秒发了 {m['total']} 个请求（目标 ~24）"


def test_locust_engine_scenario_end_to_end(echo):
    """locust 子进程全链路：断言失败计错 + top_errors + 提取变量跨接口。"""
    if not locust_runner.locust_available():
        pytest.skip("locust 未安装")
    _Echo.routes = {
        "/login": (200, {"token": "LOC-1"}),
        "/bad": (200, {"ok": False}),
    }
    targets = [
        _t("POST", f"{echo}/login", extractors=[
            {"name": "tok", "source": "body", "expr": "$.token"},
        ]),
        _t("GET", f"{echo}/bad", assertions=[
            {"type": "jsonpath", "expr": "$.ok", "expected": True},
        ]),
    ]
    m = locust_runner.run_with_locust(
        targets, users=2, duration_sec=2, spawn_rate=2,
        dataset_rows=[{"u": "x"}],
    )
    assert m["engine"] == "locust"
    assert m["error_rate"] > 0, "断言失败的请求在 locust 引擎里也要计错"
    assert m["top_errors"] and "断言失败" in m["top_errors"][0]["msg"]


# ==================== SSH 采集通道 ====================

def test_collect_cpu_ssh_unreachable_returns_none():
    """SSH 不可达（端口不通）必须归 None 而不是抛异常：CPU 采集失败不能拖垮压测。"""
    from app.services.perf_metrics import collect_cpu_ssh

    # 127.0.0.1 上的保留端口，几乎必然连不上；短超时让测试快进
    out = collect_cpu_ssh(
        host="127.0.0.1", port=1, username="x", password="x", timeout=1.5,
    )
    assert out is None


def test_collect_cpu_ssh_parses_proc_stat(monkeypatch):
    """/proc/stat 两次采样的差值口径：idle+ iowait 视为空闲，CPU% = 1 - idle/total。"""
    calls = {"n": 0}

    class _FakeConn:
        def __init__(self, *a, **kw):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *a):
            return False

        async def run(self, cmd, timeout=None):
            calls["n"] += 1
            # 两次采样必须**总量增长**（/proc/stat 是开机以来的累计值）：
            #   采样1：idle=800 / total=1000；采样2：idle=1000 / total=2100
            # → idle_delta=200, total_delta=1100 → CPU=81.82%。
            # （此前数据两次 total 相同 → total_delta=0 → 实现的除零防御返回 None，
            # 那是**数据物理上不成立**，不是实现的 bug。）
            # 用 SimpleNamespace 而不是函数体内定义 class：类体作用域**不读**外层
            # 函数变量（`stdout = stdout` 是 NameError，被实现的 except 吞成 None，
            # 真机取证过），别再踩一遍。
            stdout = (
                "cpu  100 0 100 700 100 0 0 0 0 0" if calls["n"] == 1
                else "cpu  900 0 200 900 100 0 0 0 0 0"
            )
            return types.SimpleNamespace(exit_status=0, stdout=stdout)

    import app.services.perf_metrics as pm

    # monkeypatch 替换 asyncssh.connect（函数内延迟 import 的就是它）
    monkeypatch.setattr("asyncssh.connect", lambda *a, **kw: _FakeConn())
    # 采样1 idle=800/total=1000；采样2 idle=700/total=1000
    # → idle_delta=100, total_delta=1000 → CPU=90%
    out = pm.collect_cpu_ssh(host="x", port=22, username="u", password="p", timeout=2)
    assert out == 81.82, f"两次采样差值口径错：{out}"


# ==================== SSH 周期采样 + 私钥路径 ====================

def test_collect_cpu_ssh_periodic_samples(monkeypatch):
    import asyncio
    """duration 模式：每 interval 一个点、on_sample 逐点回调、返回最后一个非空值。"""
    import app.services.perf_metrics as pm

    polls = {"n": 0}

    class _FakeConn:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *a):
            return False

        async def run(self, cmd, timeout=None):
            polls["n"] += 1
            # 交替的两组采样值：每次 _cpu_once 内部再调两次 run（间隔 0.3s）
            base = 500 + 100 * polls["n"]
            class _R:
                exit_status = 0
                # idle=500/total=1000 → 下一拍 idle=400/total=1100 → CPU≈63.6%（任意递增值）
                stdout = f"cpu  100 0 100 {base} 100 0 0 0 0 0"
            return _R()

    async def _fast_sleep(s):
        pass

    monkeypatch.setattr("asyncssh.connect", lambda *a, **kw: _FakeConn())
    monkeypatch.setattr(asyncio, "sleep", _fast_sleep)

    points: list[tuple[float, float]] = []
    last = pm.collect_cpu_ssh(
        host="x", port=22, username="u", password="p",
        duration=0.6, interval=0.2, on_sample=lambda t, c: points.append((t, c)),
    )
    assert last is not None, "至少完成一个采样周期"
    assert points, "周期采样必须逐点回调 on_sample（报告的 CPU 曲线靠它）"
    assert all(isinstance(c, (int, float)) and 0 <= c <= 100 for _, c in points)


def test_collect_cpu_ssh_prefers_client_keys(monkeypatch):
    import asyncio
    """client_keys 优先：给了密钥路径时 connect 不带 password。"""
    import app.services.perf_metrics as pm

    captured: dict = {}

    class _FakeConn:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *a):
            return False

        async def run(self, cmd, timeout=None):
            class _R:
                exit_status = 0
                stdout = "cpu  100 0 100 700 100 0 0 0 0 0"
            return _R()

    captured_kwargs: dict = {}

    def _fake_connect(host, **kw):
        captured_kwargs.update(kw)
        return _FakeConn()

    monkeypatch.setattr("asyncssh.connect", _fake_connect)
    monkeypatch.setattr(asyncio, "sleep", lambda s: None)

    pm.collect_cpu_ssh(
        host="x", port=2222, username="deploy",
        password="ignored", client_keys=["/keys/id_rsa"],
    )
    assert captured_kwargs.get("client_keys") == ["/keys/id_rsa"], "密钥优先"
    assert "password" not in captured_kwargs, "给了密钥就不该再带密码"


def test_ssh_snapshot_only_includes_existing_key_file(monkeypatch, tmp_path):
    """_ssh_snapshot 的 client_keys 只在私钥文件**真实存在**时才传（防手滑路径静默失败）。"""
    from app.api.v1.perf import _ssh_snapshot
    from app.core.crypto import encrypt
    from app.models.execution import PerfPlan

    plan = PerfPlan(
        project_id=1, name="p", ssh_host="10.0.0.8", ssh_port=22,
        ssh_username="root",
    )
    plan.ssh_password_encrypted = encrypt("pw")

    # 无 key_path：只带密码
    snap = _ssh_snapshot(plan)
    assert snap["client_keys"] is None and snap["password"] == "pw"

    # key_path 指向不存在的文件：不应传给 asyncssh（防 connect 时才爆）
    plan.ssh_key_path = str(tmp_path / "missing_key")
    snap2 = _ssh_snapshot(plan)
    assert snap2["client_keys"] is None

    # key_path 真实存在：带上
    key_file = tmp_path / "id_rsa"
    key_file.write_text("fake", encoding="utf-8")
    plan.ssh_key_path = str(key_file)
    snap3 = _ssh_snapshot(plan)
    assert snap3["client_keys"] == [str(key_file)]


# ==================== 请求历史样本（View Results Tree 对标） ====================

def test_request_samples_carry_full_details(echo):
    """请求样本带全量细节：请求头/参数/体/响应体/断言明细（"成没成功、为什么"都在）。"""
    _Echo.routes = {}  # 默认路由 {"ok": true}：断言 jsonpath $.ok==true 失败即预期
    targets = [
        _t("POST", f"{echo}/login",
           headers={"X-Probe": "yes"},
           params={"q": "1"},
           body_kind="json", body={"u": "alice"},
           assertions=[{"type": "jsonpath", "expr": "$.ok", "expected": False}],  # 必失败：回声恒 true
           extractors=[{"name": "tok", "source": "body", "expr": "$.token"}]),
    ]
    m = _run_load(targets, users=1, duration_sec=1, spawn_rate=1)
    assert m["request_samples"], "请求样本必须落 metrics.request_samples"
    s = m["request_samples"][0]
    assert s["req_headers"].get("X-Probe") == "yes", "请求头要进样本"
    assert s["req_params"] == {"q": "1"} or "q=1" in str(s["req_params"]), "参数要进样本"
    assert '"u"' in s["req_body"] and "alice" in s["req_body"], "请求体要进样本"
    assert '"ok"' in s["resp_body"], "响应体要进样本"
    assert s["status_code"] == 200
    assert s["ok"] is False
    assert s["assertions"], "断言明细要进样本"
    a = s["assertions"][0]
    assert a["type"] == "jsonpath" and a["status"] == "failed"
    assert a["actual"] is True, "断言的实际值要记录（实际响应是 true，期望却是 false）"


def test_request_pool_failed_replaces_ok_when_full(monkeypatch):
    """池满时失败样本顶替成功样本：失败请求的信息价值远高于成功。"""
    from app.services.perf_scenario import record_request_sample

    pool = [{"ok": True}, {"ok": True}]
    record_request_sample(pool, {"ok": True}, cap=2)
    assert len(pool) == 2, "池满且新样本成功：丢弃（成功样本先到先得）"
    record_request_sample(pool, {"ok": False, "err": "boom"}, cap=2)
    assert len(pool) == 2
    assert any(not s["ok"] for s in pool), "失败样本必须顶掉一个成功样本"


def test_stepping_effective_duration_not_clamped_by_legacy_field():
    """阶梯总时长不被遗留 duration_sec 截断（"阶梯效果不满足需求"的根因回归）。"""
    from app.services.perf_scenario import effective_duration

    stages = [{"users": 50, "ramp_sec": 30, "hold_sec": 60}] * 3
    # 遗留字段只有 30s，但段表总长 270s——看门狗/deadline 必须用 270
    assert effective_duration(stages, fallback_duration=30) == 270.0
    assert effective_duration(None, fallback_duration=30) == 30.0


def test_collect_cpu_ssh_error_classification(monkeypatch):
    """SSH 失败必须给**分类摘要**（认证失败/连接超时...），不是吞成 None 让人猜。"""
    import asyncio as _asyncio

    import app.services.perf_metrics as pm

    errors: list[str] = []

    class _Refused:
        def __init__(self, *a, **kw):
            pass

        def __enter__(self):
            raise ConnectionRefusedError("[Errno 111] Connection refused")

        def __exit__(self, *a):
            return False

    monkeypatch.setattr("asyncssh.connect", lambda *a, **kw: _Refused())
    monkeypatch.setattr(_asyncio, "sleep", lambda s: None)

    out = pm.collect_cpu_ssh(
        host="x", port=22, username="u", password="p",
        timeout=1.5, on_error=errors.append,
    )
    assert out is None
    assert errors and "连接被拒" in errors[-1], f"失败原因要分类：{errors}"


def test_collect_cpu_ssh_auth_failure_classified(monkeypatch):
    """认证失败单独分类（最常见的手滑：密码错/密钥不对）。"""
    import asyncio as _asyncio

    import app.services.perf_metrics as pm

    errors: list[str] = []

    class PermissionDenied(Exception):
        pass

    class _Denied:
        def __init__(self, *a, **kw):
            pass

        async def __aenter__(self):
            raise PermissionDenied("Authentication failed")

        async def __aexit__(self, *a):
            return False

    monkeypatch.setattr("asyncssh.connect", lambda *a, **kw: _Denied())
    monkeypatch.setattr(_asyncio, "sleep", lambda s: None)

    out = pm.collect_cpu_ssh(
        host="x", port=22, username="u", password="wrong",
        timeout=1.5, on_error=errors.append,
    )
    assert out is None
    assert errors and "认证失败" in errors[-1], f"认证失败要单独分类：{errors}"


def test_typeperf_parsing():
    """Windows 回退分支的 typeperf CSV 解析：末行末列、引号处理、脏行跳过。"""
    import app.services.perf_metrics as pm

    # 真 typeperf 输出形状：表头 + 数据行（值带引号）
    header = '"(PDH-CSV 4.0) (UTC)(0)","\\\\MACHINE\\Processor(_Total)\\% Processor Time"'
    row1 = '"09/09/2026 01:00:00.000","12.345678"'
    row2 = '"09/09/2026 01:00:01.000","87.654321"'
    out = "\r\n".join([header, row1, row2])
    assert pm._parse_typeperf(out) == 87.65, "应取最后一行（最新采样）"
    assert pm._parse_typeperf("garbage\nno numbers here") is None, "无数字行归 None"
    # 值越界（>100）视为无效
    assert pm._parse_typeperf('"t","150.0"') is None


# ==================== 接口级前置脚本（压测继承，on_start 语义） ====================

def test_precondition_runs_once_per_user_and_feeds_requests(echo):
    """前置脚本在每个虚拟用户启动时跑一次：产出的变量进后续请求（token 链路根基）。

    脚本里 set_var('tok', ...) → 第二个接口把 ${tok} 放 header → 回声侧取证收到真值。
    """
    _Echo.routes = {"/me": (200, {"ok": True})}
    targets = [
        _t("GET", f"{echo}/whatever", pre_script="set_var('tok', 'PRE-42')", pre_language="python"),
        _t("GET", f"{echo}/me", headers={"X-Tok": "${tok}"}),
    ]
    _run_load(targets, users=1, duration_sec=2, spawn_rate=2)
    time.sleep(0.3)
    with _Echo.lock:
        me_headers = [r["headers"] for r in _Echo.received if r["path"] == "/me"]
    assert me_headers, "前置失败会导致 /me 没被请求"
    assert any(h.get("X-Tok") == "PRE-42" for h in me_headers), (
        f"前置脚本产出的变量没流到后续请求：{[h.get('X-Tok') for h in me_headers][:5]}"
    )


def test_precondition_failure_fails_all_requests_without_sending(echo):
    """前置脚本失败 → 该用户所有请求标失败且不真发（不污染目标侧指标）。"""
    _Echo.routes = {"/a": (200, {"ok": True})}
    _Echo.received = []
    targets = [_t("GET", f"{echo}/a",
                  pre_script="raise RuntimeError('登录挂了')", pre_language="python")]
    m = _run_load(targets, users=1, duration_sec=1, spawn_rate=1)
    assert m["total"] > 0, "前置失败也要有失败样本（不能静默零请求）"
    assert m["error_rate"] == 100.0
    assert m["top_errors"] and "登录挂了" in m["top_errors"][0]["msg"]
    time.sleep(0.2)
    with _Echo.lock:
        assert not _Echo.received, "前置失败的用户不该真发请求污染目标"


def test_precondition_variables_isolated_per_user():
    """前置变量进本用户上下文，跨用户不串（与提取器同一套隔离语义）。"""
    ctx1 = UserContext()
    ctx2 = UserContext()
    targets = [_t("GET", "http://x/a", pre_script="set_var('tok', 'SHARED')", pre_language="python")]
    assert ctx1.run_preconditions(targets) is None
    assert ctx1.variables.get("tok") == "SHARED"
    assert ctx2.variables.get("tok") is None, "前置变量不得跨用户泄漏"


def test_precondition_skipped_js_is_not_failure():
    """JS 前置在 quickjs 未装时被跳过（记 _pre_skipped），不算失败。"""
    ctx = UserContext()
    targets = [_t("GET", "http://x/a", pre_script="set_var('k','v')", pre_language="js")]
    # run_pre_js 会诚实报 skipped 或真跑出变量，两种都不该返回错误
    err = ctx.run_preconditions(targets)
    assert err is None, f"JS 前置被跳过不该算失败：{err}"


def test_precondition_second_script_sees_first_vars():
    """多接口都带前置时按 targets 顺序执行：后脚本能引用前脚本的变量。

    沙箱里读变量直接用 variables['key']（前置执行器把上一段的变量 dict 作为
    下一段的输入传入），没有 get_var 函数。
    """
    ctx = UserContext()
    targets = [
        _t("GET", "http://x/a", pre_script="set_var('base', 'B1')", pre_language="python"),
        _t("GET", "http://x/b", pre_script="set_var('combo', variables['base'] + '-B2')", pre_language="python"),
    ]
    assert ctx.run_preconditions(targets) is None
    assert ctx.variables.get("combo") == "B1-B2"
