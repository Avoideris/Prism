"""分布式压测的父进程编排：起 master 子进程、行泵收帧、降级与指标透传。

**进程模型**（与单机 locust_runner 同一套协议）：

    perf_runs._run_engine（事件循环线程）
      └─ run_distributed(...)  ← 本模块：Popen 起 master 子进程
            master 子进程（locust_runner._run_locust_master，gevent）
              ├─ create_master_runner(0.0.0.0:<PERF_MASTER_BIND_PORT>)
              ├─ 等 worker 连入 → send_message("prism_config", 全量配置) → 等 ack
              ├─ runner.start(users, spawn_rate)   ← locust 按类名分发用户数
              ├─ worker 每 3s 汇报 stats（master 聚合进 env.stats）
              └─ stop-file / 到点 → runner.stop(向 worker 广播) → 聚合终帧

父进程侧的 stdout 行泵与单机 `run_with_locust` 同构，刻意不抽象基类（合并的收益抵不过回归面）。

降级链（在 perf_runs._run_engine）：distributed → local locust → httpx。
worker 没连上 / 中途全掉线 → RuntimeError → 上层降级并如实注明。
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import threading
import time
from typing import Any

from app.config import settings
from app.core.child_env import build_child_env
from app.services.locust_runner import (
    RESULT_PREFIX,
    _metrics_from_ticks,
    _stop_file_path,
)
from app.services.perf_scenario import effective_duration

# 逐秒帧前缀复用单机的（master 子进程当前不产 tick——worker 汇报 3s 粒度，
# tick 在父进程侧按 env.stats 差分补齐；前缀共用保持协议统一）


_bind_probe_result: dict[str, Any] = {}


def _bind_probe_ok() -> bool:
    """预检 master 的 zeromq bind 是否可用（结果缓存，进程内只探一次）。

    为什么要有这步：locust 的 zmqrpc 写死 `IPV6=1`，带 VPN/虚拟网卡的主机上
    bind `0.0.0.0` 会报 `No such device`（2026-09-08 真机取证）——真等 master
    子进程炸掉再降级要白等 30s+，这里 100ms 内就能给出结论并把原因留给
    engine_note（probe 失败详情存模块级变量，run_distributed 抛错时带上）。
    """
    if "ok" in _bind_probe_result:
        return _bind_probe_result["ok"]
    try:
        import zmq.green as zmq  # locust 用的就是 green 版，行为一致

        ctx = zmq.Context()
        try:
            sock = ctx.socket(zmq.ROUTER)
            try:
                sock.setsockopt(zmq.TCP_KEEPALIVE, 1)
                sock.setsockopt(zmq.TCP_KEEPALIVE_IDLE, 30)
                sock.setsockopt(zmq.IPV6, 1)
                sock.bind(f"tcp://{settings.PERF_MASTER_BIND_HOST}:{settings.PERF_MASTER_BIND_PORT}")
                _bind_probe_result["ok"] = True
            finally:
                sock.close(0)
        finally:
            ctx.term()
    except Exception as exc:  # noqa: BLE001
        _bind_probe_result["ok"] = False
        _bind_probe_result["reason"] = (
            f"master bind 预检失败（{settings.PERF_MASTER_BIND_HOST}:"
            f"{settings.PERF_MASTER_BIND_PORT}）：{type(exc).__name__}: {exc}"
        )
    return _bind_probe_result["ok"]


def distributed_available() -> bool:
    """分布式引擎可用 = 配置选了 distributed 且 locust 已安装且 master bind 可用。

    worker 是否在线不在探测范围（父进程不连 locust 的 zeromq 通道，那会引入 gevent
    依赖到 API 进程）——等 master 子进程自己发现并超时降级，代价是 30s 等待，
    由 PERF_WORKER_WAIT_SEC 控制并如实注明。
    """
    if (settings.PERF_ENGINE or "local").lower() != "distributed":
        return False
    import importlib.util

    try:
        if importlib.util.find_spec("locust") is None:
            return False
    except Exception:  # noqa: BLE001
        return False
    # bind 预检失败 → 不可用（原因存 _bind_probe_result["reason"]，降级时带上）
    return _bind_probe_ok()


def bind_probe_reason() -> str | None:
    """预检失败的原因（可用时 None）。供降级 engine_note 使用。"""
    return _bind_probe_result.get("reason")


def run_distributed(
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
    """起 master 子进程跑一轮分布式压测，返回两引擎同构的 metrics。

    :raises RuntimeError: 子进程失败 / 无 worker 连入 / 没吐出结果行——调用方降级。
        提前停止不算失败：master 侧聚合的是停机时刻的部分数据（partial=True）。
    """
    stop_file = _stop_file_path() if stop_requested is not None else None
    payload = json.dumps(
        {
            "mode": "master",
            "users": users,
            "duration_sec": duration_sec,
            "spawn_rate": spawn_rate,
            "bind_host": settings.PERF_MASTER_BIND_HOST,
            "bind_port": settings.PERF_MASTER_BIND_PORT,
            "worker_wait_sec": settings.PERF_WORKER_WAIT_SEC,
            "rps": rps,
            "dataset_rows": dataset_rows or [],
            # 阶梯段表与项目变量必须进载荷：master 靠前者编排加压，
            # worker 靠后者让接口级前置脚本取到 ${项目变量}。
            **({"stages": stages} if stages else {}),
            **({"base_vars": base_vars} if base_vars else {}),
            "targets": targets,
            **({"stop_file": stop_file} if stop_file else {}),
        },
        ensure_ascii=False,
    )

    backend_root = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    child_env = build_child_env(
        extra={"PYTHONPATH": backend_root + os.pathsep + os.environ.get("PYTHONPATH", "")}
    )
    try:
        proc = subprocess.Popen(  # noqa: S603
            [sys.executable, "-X", "utf8", __file__.replace("perf_distributed.py", "locust_runner.py")],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            errors="replace",
            env=child_env,
        )
    except Exception as exc:
        raise RuntimeError(f"master 子进程启动失败：{exc}") from exc

    stderr_tail: list[str] = []
    ticks: list[dict[str, Any]] = []
    result: dict[str, Any] | None = None
    stop_sent = False
    grace_deadline: float | None = None
    # 看门狗：按**有效时长**（阶梯总长）+ 等待期 + 优雅收尾余量
    watchdog = threading.Timer(
        effective_duration(stages, duration_sec) + settings.PERF_WORKER_WAIT_SEC + 90,
        proc.kill,
    )
    watchdog.daemon = True
    watchdog.start()

    def _drain_stderr() -> None:
        try:
            for ln in proc.stderr:
                stderr_tail.append(ln)
        except Exception:  # noqa: BLE001
            pass

    drain = threading.Thread(target=_drain_stderr, daemon=True)
    drain.start()
    try:
        assert proc.stdin is not None and proc.stdout is not None
        proc.stdin.write(payload)
        proc.stdin.close()
        while True:
            if stop_requested is not None and stop_requested.is_set() and not stop_sent and stop_file:
                stop_sent = True
                grace_deadline = time.monotonic() + 30
                try:
                    with open(stop_file, "w", encoding="utf-8") as f:
                        f.write("stop")
                except Exception:  # noqa: BLE001
                    pass
            line = proc.stdout.readline()
            if not line:
                break
            if line.startswith(RESULT_PREFIX):
                result = json.loads(line[len(RESULT_PREFIX):])
                break
            if line.startswith("PRISM_PERF_TICK "):
                try:
                    tick = json.loads(line[len("PRISM_PERF_TICK "):])
                except json.JSONDecodeError:
                    continue
                ticks.append(tick)
                if on_tick is not None:
                    try:
                        on_tick(tick)
                    except Exception:  # noqa: BLE001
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
        drain.join(timeout=1.0)

    if result is not None:
        # master 聚合的 timeline 桶可能带 avg_rt_ms=0（当前无通道传逐秒延迟），如实标注
        if ticks and not result.get("timeline") and result.get("total") is not None:
            result["timeline"] = [
                {k: t[k] for k in ("sec", "rps", "avg_rt_ms", "errors", "users")} for t in ticks
            ]
        return result

    if ticks:
        note = (
            "压测已被手动停止，仅有逐秒汇总（无分位/逐接口明细）"
            if stop_sent
            else "master 子进程异常退出，仅有逐秒汇总"
        )
        probe_reason = bind_probe_reason()
        if probe_reason:
            note = f"{note}；{probe_reason}"
        return _metrics_from_ticks(
            ticks, users=users, spawn_rate=spawn_rate, duration_sec=duration_sec,
            engine="locust-distributed", note=note,
        )

    tail = ("".join(stderr_tail))[-600:]
    raise RuntimeError(f"master 子进程没有返回指标（exit={proc.poll()}）：{tail}")
