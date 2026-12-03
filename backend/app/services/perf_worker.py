"""分布式压测的 worker 常驻守护（容器入口，见 docker-compose 的 perf-worker 服务）。

生命周期：
    等 master（backend:<PERF_MASTER_BIND_PORT>）能连上 → 连 master → 阻塞等 ``prism_config``
    消息 → ack（``prism_ready``）→ 在 worker_report 事件里监控 master 存活
    → master 发原生 spawn/stop 消息 → 本地重建同名 ApiUser 施压
    → 收到 quit 消息退出本进程（容器 restart 兜底重连）。

master 不在时本进程**不退出**，先 TCP 探活再连（见 ``_wait_for_master``）。locust 自己的
``connect_to_master`` 连不上时会阻塞 60×5s 才抛 ``ConnectionError``；异常冒出去就等于容器退出，
被 ``restart: unless-stopped`` 每 5 分钟白拉起一次——``PERF_ENGINE=agent`` 时 backend 根本没有
locust master，这会变成永久崩溃环（真机取证：05:45:13 抛错 → 05:45:14 重启 → restarts 一路涨）。

worker 侧没有本地 runner/Environment.start，完全由 master 的 spawn 消息驱动（按类名解析）；
本地重建的类与单机引擎共用 `locust_runner.build_api_user_class`，断言/提取/数据集/RPS 全部同源。

不用 `locust -f`：那要求 targets 落盘成脚本文件（动态闭包类没法序列化）；常驻守护 + 自定义消息
让配置全程走内存，也不破坏 child_env 的 REDIS_URL/SECRET_KEY 剥离约定。
"""
from __future__ import annotations

import os
import socket
import sys
import time
from typing import Any

# master 不在时的探活间隔（秒）。locust 内部一次连接尝试要阻塞 60×5s，所以这里先用
# TCP 探活把「master 何时上线」的判定从 5 分钟缩到秒级，同时不再打 60 条 WARNING。
_RETRY_SEC = 5.0


def _wait_for_master(host: str, port: int) -> None:
    """阻塞到 master 端口可连为止，期间不退出进程（供容器常驻）。"""
    announced = False
    while True:
        try:
            socket.create_connection((host, port), timeout=3).close()
            return
        except OSError:
            if not announced:
                print(f"[perf-worker] waiting for master at {host}:{port}", flush=True)
                announced = True
            time.sleep(_RETRY_SEC)


def main() -> int:
    master_host = os.environ.get("PERF_MASTER_HOST", "backend")
    master_port = int(os.environ.get("PERF_MASTER_BIND_PORT", "5557"))

    # import locust = gevent monkey patch_all：worker 进程只干一件事，patch 全量安全
    from locust.env import Environment
    from locust.log import setup_logging

    from app.services.locust_runner import _make_pre_pool, build_api_user_class

    setup_logging("WARNING", None)

    # 跨轮持有：worker 是常驻进程，一轮压测结束后接着等 master 的下一条配置。
    pre_pool = None
    while True:
        _wait_for_master(master_host, master_port)

        env = Environment(user_classes=[])
        try:
            runner = env.create_worker_runner(master_host, master_port)
        except OSError:
            # 探活通过后 master 又没了（TOCTOU），或握手被拒。异常冒出去 = 容器退出 =
            # 被 restart 拉起，所以这里吞掉后退避重试。
            print("[perf-worker] connect to master failed; retrying", flush=True)
            time.sleep(_RETRY_SEC)
            continue

        cfg_box: dict[str, Any] = {}
        got_config = {"flag": False}

        def _on_prism_config(**kw) -> None:  # noqa: ANN001
            # locust 的 custom message 监听以关键字调用（environment=..., msg=...），
            # 写 positional 会 TypeError（真机取证：worker 收到配置却 ack 不出去）
            msg = kw["msg"]
            data = msg.data or {}
            cfg_box["targets"] = data.get("targets") or []
            cfg_box["dataset_rows"] = data.get("dataset_rows") or []
            cfg_box["base_vars"] = data.get("base_vars") or {}
            cfg_box["rps"] = data.get("rps")
            cfg_box["users"] = int(data.get("users") or 1)
            got_config["flag"] = True

        env.events.worker_report  # noqa: B018  只为确认事件对象存在（无操作）

        runner.register_message("prism_config", _on_prism_config)

        print(
            f"[perf-worker] connected to master {master_host}:{master_port}; waiting for config",
            flush=True,
        )
        # 等 master 分发配置（master 在所有 worker 连入后才发；这里无限等——
        # master 重启时会重新走握手，worker 容器不重启）
        while not got_config["flag"]:
            time.sleep(0.2)
            if not runner.connected:
                break

        if not got_config["flag"]:
            print("[perf-worker] master connection lost while waiting for config", flush=True)
            runner.quit()
            time.sleep(2.0)
            continue

        runner.send_message("prism_ready", {"ok": True})
        print(
            f"[perf-worker] config received: {len(cfg_box['targets'])} targets, "
            f"~{cfg_box['users']} users, rps={cfg_box['rps']}",
            flush=True,
        )

        # 本地重建同名类（locust 按 __name__ 分发数量）。rps 节流按「本 worker 将分到
        # 的用户数」均摊不了（master 决定分配），按总量 users 均摊——每用户的
        # constant_throughput 是下限语义，分到更多用户时总吞吐会略高于目标，可接受。
        # 前置 worker 池每轮重建（上一轮的先回收）：每轮的 targets 可能不同，
        # 上一轮没 per_request 而这轮有（或反之）都得重新判定。
        if pre_pool is not None:
            pre_pool.close()
        pre_pool = _make_pre_pool(cfg_box["targets"], cfg_box["users"])
        ApiUser, _samples, _requests = build_api_user_class(
            cfg_box["targets"], cfg_box["dataset_rows"], cfg_box["users"], cfg_box["rps"],
            base_vars=cfg_box.get("base_vars"), pool=pre_pool,
        )
        env.user_classes.append(ApiUser)

        # 阻塞等 master 的 stop/quit：runner 绿色线程在 gevent hub 里收消息。
        # master 每秒发 heartbeat，断了（心跳超时）就退出重连。
        while runner.connected:
            time.sleep(1.0)
            if env.runner.state in ("stopping", "stopped") and env.runner.user_count == 0:
                # 一轮结束（master stop 或 quit）：等 master 的下一条配置
                break

        print("[perf-worker] run finished / master gone; reconnecting", flush=True)
        try:
            runner.quit()
        except Exception:  # noqa: BLE001
            pass
        time.sleep(1.0)


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except KeyboardInterrupt:
        sys.exit(0)
