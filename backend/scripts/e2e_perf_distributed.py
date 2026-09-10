"""真机取证：分布式压测全链路（需 docker compose --profile perf）。

与 `e2e_perf_run.py`（单机引擎）同款的四段式取证，差别只在第③段断言
`engine == "locust-distributed"`、worker 数体现在 metrics 的 `distributed: true`。
本地开发（无 Docker）的分布式链路取证由 `tests/test_perf_distributed.py` 的
双进程集成测试覆盖——那条用真 master/worker 子进程，本脚本验证的是**容器形态**
（compose 网络内的 master:worker 握手、worker 容器的 restart 兜底）。

前置：
  1. docker compose --profile perf up -d --scale perf-worker=2（worker ≥1 台）
  2. 根目录 .env 设 PERF_ENGINE=distributed（backend 已感知）
  3. 后端 3088 在跑（compose 里它就是 backend 容器）

用法：F:/Prism/venv/Scripts/python.exe -X utf8 scripts/e2e_perf_distributed.py
"""
from __future__ import annotations

import json
import sys
import threading
import time
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

sys.stdout.reconfigure(encoding="utf-8", errors="replace")  # Windows 控制台是 cp936

API = "http://127.0.0.1:3088/api/v1"
ECHO_PORT = 8976
_opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))

fail: list[str] = []


def ok(label: str, cond: bool, detail: str = "") -> None:
    print(("  [OK]   " if cond else "  [FAIL] ") + label + (f"  -> {detail}" if detail else ""))
    if not cond:
        fail.append(label)


def call(method: str, path: str, body=None, tok: str | None = None, timeout: int = 60):
    data = json.dumps(body, ensure_ascii=False).encode() if body is not None else None
    headers = {"Content-Type": "application/json"}
    if tok:
        headers["Authorization"] = f"Bearer {tok}"
    req = urllib.request.Request(API + path, data=data, method=method, headers=headers)
    try:
        with _opener.open(req, timeout=timeout) as resp:
            raw = resp.read()
            return resp.status, (json.loads(raw) if raw else None)
    except urllib.error.HTTPError as exc:
        raw = exc.read() or b""
        try:
            return exc.code, json.loads(raw)
        except Exception:  # noqa: BLE001
            return exc.code, raw.decode("utf-8", "replace")
    except Exception as exc:  # noqa: BLE001
        return 0, f"{type(exc).__name__}: {exc}"


class _Echo(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    hits = 0
    lock = threading.Lock()

    def _reply(self) -> None:
        length = int(self.headers.get("Content-Length") or 0)
        if length:
            self.rfile.read(length)
        with _Echo.lock:
            _Echo.hits += 1
        payload = b'{"ok":true}'
        self.send_response(200)
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)

    do_GET = do_POST = _reply

    def log_message(self, *a) -> None:
        pass


def main() -> int:
    srv = ThreadingHTTPServer(("127.0.0.1", ECHO_PORT), _Echo)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    print(f"回声服务已起：127.0.0.1:{ECHO_PORT}（本机回声供 worker 容器施压——"
          "worker 在容器网络里打不到宿主机 127.0.0.1，见第②段的回声地址说明）")
    # 注意：worker 容器连宿主机回声要用 host.docker.internal（Docker Desktop）。
    # 本脚本在宿主机起回声，接口资产路径写 host.docker.internal:<port>，
    # 容器内解析到宿主机的这个端口——Linux 引擎用户需在 compose 加 extra_hosts。

    status, body = call("POST", "/auth/login", {"username": "admin", "password": "admin123"})
    if status != 200:
        print(f"登录失败 {status}（后端 3088 起了吗）")
        return 1
    tok = body["access_token"]

    plan_id = group_id = api_id = None
    try:
        status, projects = call("GET", "/projects", tok=tok)
        plist = projects if isinstance(projects, list) else (projects or {}).get("items") or []
        if not plist:
            print("库里没有项目")
            return 1
        pid = plist[0]["id"]

        # ---- ① limits 断言引擎模式 ----
        status, lim = call("GET", "/perf/limits", tok=tok)
        engine = ((lim or {}).get("data") or {}).get("engine")
        ok("PERF_ENGINE=distributed 已被后端感知", engine == "distributed", f"engine={engine}")

        # ---- ② 造资产 → 计划 → 线程组 ----
        echo_host = "host.docker.internal"  # worker 容器视角的宿主机
        status, api = call("POST", "/design/apis", {
            "project_id": pid, "name": "取证 分布式目标",
            "method": "GET", "path": f"http://{echo_host}:{ECHO_PORT}/dist/ping",
        }, tok)
        api_id = (api or {}).get("id") or ((api or {}).get("data") or {}).get("id")
        ok("接口资产建好（host.docker.internal 指宿主机回声）", bool(api_id), str(api)[:120])
        if not api_id:
            return 1

        status, res = call("POST", "/perf/plans", {"project_id": pid, "name": "取证 分布式计划"}, tok)
        plan_id = ((res or {}).get("data") or {}).get("id")
        status, res = call(
            "POST", f"/perf/plans/{plan_id}/groups",
            {"name": "取证 分布式组", "users": 8, "spawn_rate": 4, "duration_sec": 5,
             "api_ids": [api_id]},
            tok,
        )
        group_id = ((res or {}).get("data") or {}).get("id")
        ok("线程组建好", bool(group_id), str(res)[:120])
        if not (plan_id and group_id):
            return 1

        # ---- ③ 压测：立案 → SSE 终帧 ----
        echo_before = _Echo.hits
        status, run = call("POST", "/perf/run", {"group_id": group_id}, tok, timeout=30)
        ok("立案返回", status == 200 and (run or {}).get("data", {}).get("status") == "running",
           str(run)[:160])
        if status != 200:
            return 1
        rid = run["data"]["result_id"]

        m, terminal = _stream_until_done(tok, rid, timeout=120)
        echo_hits = _Echo.hits - echo_before
        ok("终帧是 done", (terminal or {}).get("type") == "done", str((terminal or {}).get("type")))
        ok("引擎是分布式（locust-distributed）", (m or {}).get("engine") == "locust-distributed",
           str((m or {}).get("engine")))
        ok("master 聚合标记在（distributed=true）", (m or {}).get("distributed") is True,
           str((m or {}).get("distributed")))
        ok("总请求数 > 0（worker 容器真发出了请求）", (m or {}).get("total", 0) > 0,
           str((m or {}).get("total")))
        ok("回声侧独立计数对上（±5%）",
           echo_hits > 0 and abs(echo_hits - (m or {}).get("total", 0)) / max(echo_hits, 1) <= 0.05,
           f"回声 {echo_hits} vs 引擎 {(m or {}).get('total')}")
        ok("per_api 从 master 聚合态还原", bool((m or {}).get("per_api")),
           json.dumps((m or {}).get("per_api", [])[:1], ensure_ascii=False))
        ok("latency_hist 诚实置空（原始样本只在 worker 侧）", (m or {}).get("latency_hist") == [])
        print(f"  metrics 摘要: total={m.get('total')} tps={m.get('tps')} "
              f"error_rate={m.get('error_rate')} elapsed={m.get('elapsed_sec')}")

        # ---- ④ 历史读回 ----
        status, hist = call("GET", f"/perf/plans/{plan_id}/results", tok=tok)
        top = (((hist or {}).get("data") or [{}]))[0]
        ok("历史里终态为 done 且引擎正确",
           top.get("status") == "done" and (top.get("metrics") or {}).get("engine") == "locust-distributed",
           json.dumps({k: top.get(k) for k in ("id", "status")}, ensure_ascii=False))
    finally:
        if plan_id:
            call("DELETE", f"/perf/plans/{plan_id}", tok, timeout=20)
        if api_id:
            call("DELETE", f"/design/apis/{api_id}", tok, timeout=20)
        srv.shutdown()
        srv.server_close()

    print()
    if fail:
        print(f"{len(fail)} 项失败：")
        for f in fail:
            print(f"  - {f}")
        return 1
    print("全部通过")
    return 0


def _stream_until_done(tok: str, rid: int, timeout: int = 120):
    """订阅 /perf/results/{rid}/stream 直到终帧，返回 (metrics, terminal)。"""
    req = urllib.request.Request(
        f"{API}/perf/results/{rid}/stream",
        headers={"Authorization": f"Bearer {tok}", "Accept": "text/event-stream"},
    )
    terminal = None
    metrics = None
    t0 = time.time()
    try:
        with _opener.open(req, timeout=timeout) as resp:
            buf = b""
            for raw in resp:
                if time.time() - t0 > timeout:
                    break
                buf += raw
                while b"\n\n" in buf:
                    frame, buf = buf.split(b"\n\n", 1)
                    for line in frame.decode("utf-8", "replace").splitlines():
                        if not line.startswith("data:"):
                            continue
                        try:
                            evt = json.loads(line[5:].strip())
                        except json.JSONDecodeError:
                            continue
                        if evt.get("type") in ("done", "stopped", "failed"):
                            terminal = evt
                            metrics = evt.get("metrics")
                            return metrics, terminal
    except Exception as exc:  # noqa: BLE001
        print(f"  [WARN] 流读取异常：{type(exc).__name__}: {exc}")
    return metrics, terminal


if __name__ == "__main__":
    raise SystemExit(main())
