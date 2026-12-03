"""分布式压测：master stats 聚合、引擎分支选择，以及**真双进程**全链路。

纯函数部分打桩即可；进程部分起真 master 子进程 + 真 worker 守护子进程 + 回声服务
（本机 127.0.0.1，不需要 Docker）——配置分发（自定义消息）、用户类本地重建、
按名分发施压、stats 聚合、优雅停止，这一整条链不真跑一遍等于没测。
"""
from __future__ import annotations

import json
import subprocess
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

pytestmark = pytest.mark.real_machine

from app.services import locust_runner, perf_runs


class _Echo(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def _reply(self) -> None:
        length = int(self.headers.get("Content-Length") or 0)
        if length:
            self.rfile.read(length)
        payload = b'{"ok":true}'
        self.send_response(200)
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)

    do_GET = do_POST = _reply

    def log_message(self, *a) -> None:
        pass


@pytest.fixture()
def echo():
    srv = ThreadingHTTPServer(("127.0.0.1", 0), _Echo)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        yield f"http://127.0.0.1:{srv.server_port}"
    finally:
        srv.shutdown()
        srv.server_close()


# ==================== 纯函数 ====================

def test_distributed_available_requires_engine_switch(monkeypatch):
    """PERF_ENGINE 默认 local → 分布式不可用；切 distributed 且装了 locust 才可用。"""
    from app.services import perf_distributed

    monkeypatch.setattr("app.config.settings.PERF_ENGINE", "local")
    assert perf_distributed.distributed_available() is False
    monkeypatch.setattr("app.config.settings.PERF_ENGINE", "distributed")
    assert perf_distributed.distributed_available() is True, "本机装了 locust（前置取证见 test_perf_load）"


def test_engine_branch_order_distributed_first(monkeypatch):
    """降级链：distributed → local locust → httpx，且每次降级留痕。"""
    from app.services import perf_distributed
    from app.services.perf_runs import PerfRun, _run_engine

    run = PerfRun(result_id=1, plan_id=1, group_id=1,
                  exec_targets=[{"method": "GET", "url": "http://x/"}], exec_users=1,
                  exec_duration=1, exec_spawn_rate=1)

    # 1) 分布式成功：engine 保持 master 聚合的名
    monkeypatch.setattr(perf_distributed, "distributed_available", lambda: True)
    monkeypatch.setattr(
        perf_distributed, "run_distributed",
        lambda *a, **kw: {"engine": "locust-distributed", "total": 5, "tps": 5.0,
                          "error_rate": 0.0, "avg_rt_ms": 1, "p95_ms": 1},
    )
    m = _run_engine(run)
    assert m["engine"] == "locust-distributed"

    # 2) 分布式失败 → 降级本地 locust，note 留痕
    def _boom(*a, **kw):
        raise RuntimeError("没有 worker 连入")
    monkeypatch.setattr(perf_distributed, "run_distributed", _boom)
    monkeypatch.setattr(locust_runner, "locust_available", lambda: True)
    monkeypatch.setattr(
        locust_runner, "run_with_locust",
        lambda *a, **kw: {"engine": "locust", "total": 5, "tps": 5.0,
                          "error_rate": 0.0, "avg_rt_ms": 1, "p95_ms": 1},
    )
    m = _run_engine(run)
    assert m["engine"] == "locust"
    assert "分布式引擎不可用" in (m.get("engine_note") or ""), "降级必须留痕"

    # 3) locust 也失败 → httpx 兜底
    monkeypatch.setattr(locust_runner, "run_with_locust", _boom)
    run2 = PerfRun(result_id=2, plan_id=1, group_id=1,
                   exec_targets=[{"method": "GET", "url": "http://127.0.0.1:9/x"}],
                   exec_users=1, exec_duration=1, exec_spawn_rate=1)
    m = _run_engine(run2)
    assert m["engine"] == "httpx"


def test_metrics_from_master_stats_restores_shape():
    """master stats 快照 → 两引擎同构 metrics：分位/per_api 可还原、hist 诚实退化。"""
    class _Entry:
        def __init__(self, name, method, n, avg, p95, fails):
            self.name, self.method, self.num_requests = name, method, n
            self.avg_response_time, self.num_failures = avg, fails
            self.min_response_time = avg * 0.5
            self.max_response_time = avg * 2
            self.get_response_time_percentile = lambda q: p95 if q >= 0.95 else avg
    class _Total(_Entry):
        num_reqs_per_sec = {1000: 7, 1001: 9}
        num_failures_per_sec = {1001: 1}
    class _Stats:
        total = _Total("", "", 16, 12.0, 30.0, 2)
        entries = {
            "GET /a": _Entry("/a", "GET", 10, 10.0, 20.0, 0),
            "POST /b": _Entry("/b", "POST", 6, 15.0, 40.0, 2),
        }
        errors = {}
    class _Env:
        stats = _Stats()

    m = locust_runner._metrics_from_master_stats(
        _Env(), elapsed=2.0, users=4, peak_users=4, spawn_rate=4,
        duration_sec=5, stopped=False,
    )
    assert m["engine"] == "locust-distributed"
    assert m["total"] == 16 and m["errors"] == 2
    assert m["error_rate"] == 12.5
    assert m["tps"] == 8.0
    assert m["avg_rt_ms"] == 12.0 and m["p95_ms"] == 30.0
    assert m["percentiles"] and m["percentiles"][0]["label"] == "P50"
    assert m["latency_hist"] == [], "无原始延迟样本：hist 必须诚实置空"
    assert {r["name"] for r in m["per_api"]} == {"GET /a", "POST /b"}
    assert m["timeline"], "epoch 秒桶应还原成 0 基 timeline"
    assert m["distributed"] is True


# ==================== 真双进程集成 ====================

def _spawn(script_path: str, cfg: dict | None, env_extra: dict) -> subprocess.Popen:
    import os

    # backend 根 = locust_runner(services) 上溯三级：services→app→backend
    backend_root = os.path.dirname(
        os.path.dirname(os.path.dirname(os.path.abspath(locust_runner.__file__)))
    )
    env = dict(os.environ)
    # 子进程要 import app.*（worker 的引擎工厂、master 的渲染层）——生产里由
    # build_child_env 补 PYTHONPATH，测试直接以 backend 根为 cwd 并补同款
    env["PYTHONPATH"] = backend_root + os.pathsep + env.get("PYTHONPATH", "")
    env.update(env_extra)
    args = [sys.executable, "-X", "utf8", script_path]
    return subprocess.Popen(
        args,
        stdin=subprocess.PIPE if cfg is not None else None,
        stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        text=True, encoding="utf-8", errors="replace", env=env,
        cwd=backend_root,
    )


def test_two_process_distributed_roundtrip(echo):
    """master 子进程 + worker 守护子进程 + 回声服务：配置分发→采集→终帧→优雅停止。

    worker 用 perf_worker.main 起守护循环（独立子进程，与生产容器形态一致——
    import locust 就 monkey patch 整个进程，不能与 master 同进程）。
    """
    if not locust_runner.locust_available():
        pytest.skip("locust 未安装")
    runner_path = locust_runner.__file__
    worker_path = __import__("app.services.perf_worker", fromlist=["main"]).__file__

    # worker 子进程：守护循环，连本机 master。
    # 端口随机分配（bind_to_random_port 语义）：固定端口会被前一套件的残留
    # TIME_WAIT 占住，真机套件连跑时握手就失败（total=0 取证）。
    import socket as _socket

    with _socket.socket() as _s:
        _s.bind(("127.0.0.1", 0))
        free_port = _s.getsockname()[1]
    worker = _spawn(worker_path, None, {"PERF_MASTER_HOST": "127.0.0.1",
                                        "PERF_MASTER_BIND_PORT": str(free_port)})
    worker_out: list[str] = []
    threading.Thread(target=lambda: worker_out.extend(iter(worker.stdout or [])), daemon=True).start()

    master_cfg = json.dumps({
        "mode": "master",
        "users": 2,
        "duration_sec": 3,
        "spawn_rate": 2,
        "bind_port": free_port,
        "worker_wait_sec": 20,
        "targets": [{"method": "GET", "url": f"{echo}/p", "headers": {}, "params": {},
                     "body_kind": "none", "body": None}],
    })
    master = _spawn(runner_path, master_cfg, {})
    assert master.stdin is not None and master.stdout is not None
    master.stdin.write(master_cfg)
    master.stdin.close()

    # master 的 stderr 必须有人持续读：gevent/locust 的日志（心跳告警等）没人读时
    # 管道缓冲一满，master 整个写阻塞——症状就是"测试永远挂死"（真机取证）。
    master_err: list[str] = []
    threading.Thread(
        target=lambda: master_err.extend(iter(master.stderr or [])), daemon=True
    ).start()

    ticks: list[dict] = []
    result: dict | None = None
    t0 = time.time()
    for line in master.stdout:
        if line.startswith(locust_runner.RESULT_PREFIX):
            result = json.loads(line[len(locust_runner.RESULT_PREFIX):])
            break
        if line.startswith(locust_runner.TICK_PREFIX):
            ticks.append(json.loads(line[len(locust_runner.TICK_PREFIX):]))
    wall = time.time() - t0

    try:
        assert result is not None, (
            f"master 没回终帧（{wall:.0f}s）。"
            f"stderr 尾巴: {''.join(master_err)[-500:]}"
        )
        assert result["engine"] == "locust-distributed"
        assert result["total"] > 0, "分布式路径上真的发出了请求"
        assert result["per_api"], "master 聚合态能还原 per_api"
        assert result["latency_hist"] == []
        # master 子进程不产 TICK 行（tick 数据在终帧的 timeline 里：3s stats 桶还原），
        # 实时曲线由父进程 run_distributed 把 timeline 兜底进 tick 流（编排层测试覆盖）
        assert result["timeline"], "终帧的 timeline 应从 stats epoch 桶还原"
    finally:
        # terminate 优先（给 gevent 清理 zmq 句柄的机会），kill 兜底；
        # 管道必须显式关闭——worker 的读取线程挂着 iter(worker.stdout)，
        # 不关管道它就永远 EOF 不了，pytest 进程跟着无法退出（真机取证：
        # 三连跑时测试全过但会话收尾挂死，就是这个组合）。
        for proc in (master, worker):
            try:
                proc.terminate()
            except Exception:  # noqa: BLE001
                pass
        time.sleep(1.0)
        for proc in (master, worker):
            try:
                proc.kill()
            except Exception:  # noqa: BLE001
                pass
        for proc in (master, worker):
            for stream in (proc.stdin, proc.stdout, proc.stderr):
                try:
                    if stream:
                        stream.close()
                except Exception:  # noqa: BLE001
                    pass
            try:
                proc.wait(timeout=5)
            except Exception:  # noqa: BLE001
                pass
