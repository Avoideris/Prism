"""分布式压测的 worker 常驻守护（容器入口，见 docker-compose 的 perf-worker 服务）。

生命周期：
    连 master（backend:<PERF_MASTER_BIND_PORT>）→ 阻塞等 ``prism_config`` 消息
    → ack（``prism_ready``）→ 在 worker_report 事件里监控 master 存活
    → master 发原生 spawn/stop 消息 → 本地重建同名 ApiUser 施压
    → 收到 quit 消息退出本进程（容器 restart 兜底重连）。

worker 侧没有本地 runner、没有本地 Environment.start——用户完全由 master 的
spawn 消息驱动（runners.py:232 按类名解析 user_classes_by_name）。本地重建的
类与单机引擎共用同一个工厂（locust_runner.build_api_user_class），断言/提取器/
数据集行绑定/RPS 节流全部同源。

**为什么不用 `locust -f` 命令行**：那要求把 targets 写成用户脚本文件（配置落盘、
且动态闭包类没法序列化成 .py）；常驻守护 + 自定义消息分发让配置全程走内存，
child_env 的 REDIS_URL/SECRET_KEY 剥离约定也不用破坏。
"""
from __future__ import annotations

import json
import os
import sys
import time
from typing import Any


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
        env = Environment(user_classes=[])
        runner = env.create_worker_runner(master_host, master_port)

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
            f"[perf-worker] waiting for master at {master_host}:{master_port}",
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
