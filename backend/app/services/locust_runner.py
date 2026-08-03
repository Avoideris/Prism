"""基于 Locust 的性能执行器（编程式 API，无需 CLI 子进程）。

当且仅当环境安装了 locust 时被 perf.run_perf 调用；未安装则降级到
httpx + 线程池（见 perf._run_load）。这样「locust 装了就用、没装就降级」，
既消除「locust 装了但零 import」的偏离，又不强制依赖。

采用 locust 进程内 Environment：
    from locust.env import Environment
    from locust import HttpUser, task, between
    env = Environment(user_classes=[...], events=...)
    env.create_local_runner()
    runner.start(user_count, spawn_rate)
    ... 等 duration ...
    env.runner.quit()

被测目标接口以环境变量 ATP_TARGETS 传入（JSON: [{method,url}]），
避免闭包/动态生成 UserClass 的复杂度。
"""
from __future__ import annotations

import json
import os
import statistics
import time
from typing import Any


def locust_available() -> bool:
    """探测 locust 是否可 import。"""
    try:
        import locust  # noqa: F401

        return True
    except Exception:  # noqa: BLE001
        return False


def run_with_locust(targets: list[dict], users: int, duration_sec: int) -> dict[str, Any]:
    """用 locust 进程内 API 跑并发压测，返回与 _run_load 同结构 metrics。

    :param targets: [{method, url}]
    :param users: 并发用户数
    :param duration_sec: 持续秒数
    """
    # 延迟 import，保证未安装 locust 时本模块仍可被 import（仅不可被调用）
    from locust.env import Environment
    from locust import HttpUser, task, between
    from locust.log import setup_logging

    setup_logging("WARNING", None)
    os.environ["ATP_TARGETS"] = json.dumps(targets)

    class ApiUser(HttpUser):
        # locust 需要 host；每个 url 自带 host，这里给占位，请求用绝对 url
        host = targets[0]["url"].rsplit("/", 1)[0] if targets else "http://localhost"
        wait_time = between(0, 0)

        @task
        def hit(self) -> None:
            ts = json.loads(os.environ.get("ATP_TARGETS", "[]"))
            if not ts:
                return
            t = ts[int(time.time() * 100) % len(ts)]
            try:
                with self.client.request(t["method"], t["url"], catch_response=True) as r:
                    if r.status_code >= 400:
                        r.failure(f"HTTP {r.status_code}")
            except Exception as e:  # noqa: BLE001
                # locust 已计入 failure
                pass

    env = Environment(user_classes=[ApiUser])

    result_receiver: list[dict[str, Any]] = []

    def _on_request(request_type, name, response_time, response_length, exception, **kw):
        result_receiver.append(
            {
                "rt": response_time or 0,
                "ok": exception is None,
            }
        )

    env.events.request.add_listener(_on_request)

    env.create_local_runner()
    env.runner.start(user_count=users, spawn_rate=max(1, users // 5))
    started = time.time()
    while time.time() - started < duration_sec:
        time.sleep(0.2)
    env.runner.quit()

    latencies = [r["rt"] for r in result_receiver if r["rt"]]
    total = len(result_receiver)
    errors = sum(1 for r in result_receiver if not r["ok"])
    elapsed = max(time.time() - started, 0.001)

    if not latencies:
        return {
            "total": total,
            "tps": round(total / elapsed, 2),
            "avg_rt_ms": 0,
            "p95_ms": 0,
            "errors": errors,
            "error_rate": round(errors / total * 100, 2) if total else 0,
            "concurrency": users,
            "elapsed_sec": round(elapsed, 2),
            "engine": "locust",
        }

    sorted_lat = sorted(latencies)
    p95_idx = int(len(sorted_lat) * 0.95) - 1
    return {
        "total": total,
        "tps": round(total / elapsed, 2),  # 事务处理速度
        "avg_rt_ms": round(statistics.mean(latencies), 2),
        "p95_ms": round(sorted_lat[max(p95_idx, 0)], 2),
        "min_ms": round(min(latencies), 2),
        "max_ms": round(max(latencies), 2),
        "errors": errors,
        "error_rate": round(errors / total * 100, 2) if total else 0,
        "concurrency": users,  # 并发量
        "trans_per_sec": round(total / elapsed, 2),
        "elapsed_sec": round(elapsed, 2),
        # cpu 指标：服务器的 CPU 需在被测端采集（如 node_exporter），平台自身无法测，
        # 不造假为 None。
        "cpu_used": None,
        "engine": "locust",
    }
