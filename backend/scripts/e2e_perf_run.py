"""真机取证：性能测试（§3.15）从建计划到出指标能不能真跑。

对应 2026-08-23「性能测试还没测过，看下能不能用」。

为什么要带活性探针：性能测试这条路上的第一个坑不是「压测失败」而是**整个后端被冻住**
——`locust_available()` 里的 `import locust` 会执行 `gevent.monkey.patch_all()`，而进程里
只要存在第二个线程（uvicorn 必然有 anyio 线程池 + watchfiles），patch_all 就死锁在
`importlib._bootstrap._lock_unlock_module`（实测栈）。它还是在 async handler 里直接调的，
所以卡住的是事件循环，所有接口一起没响应。因此本脚本压测期间另起一个线程去打
`GET /perf/plans`：**压测中其它接口还答不答**这件事必须自己有断言，不然修完也证不出来。

四段：
  ① 本机回声服务（脚本进程内，HTTP/1.1 + Content-Length 让 keep-alive 成立）当被压目标，
     一个字节都不出网；它同时留两样取证：**独立请求计数**（引擎自报的 total 不能自己证
     自己）和**收到的报文**（证接口资产的 headers/params/body 真发出去了——旧实现只发
     method+url，缺失不报错，只让被测接口回 4xx，看着像"被测服务的问题"）。
  ② 造两个接口资产（GET 带 query params、POST 带自定义头 + JSON 体；绝对 URL 绕开环境
     拼接）→ 建计划 → 建线程组 → POST /perf/run 立案。
  ③ 订阅 `GET /perf/results/{id}/stream`：压测真正的负载窗口在这里——逐秒 tick、
     终帧 metrics、活性探针（压测中其它接口还答不答）三样一起取证；指标间互相对得上，
     且与回声服务侧独立计数一致；装了 locust 就必须真用 locust，不许静默降级。
  ④ 读回 `GET /perf/plans/{id}/results`：人事后是从历史里看的，那条路是从表里读的。

收尾把造的线程组/计划/接口删掉，并**断言** perf_results 没留孤儿行：SQLite 没开
foreign_keys pragma，`ondelete="CASCADE"` 在本机是死的，删计划时得由 delete_plan 显式
清这张表。这条不能只打印不断言——SQLite 还会复用 id，孤儿行会被下一个撞上同 id 的
计划当成自己的压测历史读出来。

用法：F:/Prism/venv/Scripts/python.exe -X utf8 scripts/e2e_perf_run.py
"""
from __future__ import annotations

import json
import sqlite3
import sys
import threading
import time
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

sys.stdout.reconfigure(encoding="utf-8", errors="replace")  # Windows 控制台是 cp936

API = "http://127.0.0.1:3088/api/v1"
ECHO_PORT = 8974
DB = Path(__file__).resolve().parent.parent / "atp_dev.db"
# 本机回环也会被系统代理代走（回的 502 里写的却是目标地址），必须显式清空代理
_opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))

fail: list[str] = []


def ok(label: str, cond: bool, detail: str = "") -> None:
    print(("  [OK]   " if cond else "  [FAIL] ") + label + (f"  -> {detail}" if detail else ""))
    if not cond:
        fail.append(label)


def call(method: str, path: str, body=None, tok: str | None = None, timeout: int = 120):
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
    except Exception as exc:  # noqa: BLE001  超时/连接被拒也要能往下判
        return 0, f"{type(exc).__name__}: {exc}"


def stream_perf(tok: str, rid, timeout: int = 180):
    """订阅一次压测的 SSE 流：GET /perf/results/{rid}/stream，读到服务端收线。

    后端会先重放历史帧再跟随，终帧（done/stopped/failed）后服务端关闭流。
    返回 (ticks, terminal_frame, wall_seconds)。
    """
    req = urllib.request.Request(
        f"{API}/perf/results/{rid}/stream",
        headers={"Authorization": f"Bearer {tok}", "Accept": "text/event-stream"},
    )
    ticks: list[dict] = []
    terminal: dict | None = None
    t0 = time.time()
    try:
        with _opener.open(req, timeout=timeout) as resp:
            buf = b""
            for raw in resp:
                buf += raw
                while b"\n\n" in buf:  # SSE 以空行分帧，半帧留缓冲
                    frame, buf = buf.split(b"\n\n", 1)
                    for line in frame.decode("utf-8", "replace").splitlines():
                        if not line.startswith("data:"):
                            continue  # ": keep-alive" 注释帧走这里
                        try:
                            evt = json.loads(line[5:].strip())
                        except json.JSONDecodeError:
                            continue
                        if evt.get("type") == "tick":
                            ticks.append(evt.get("tick") or {})
                        elif evt.get("type") in ("done", "stopped", "failed", "idle"):
                            terminal = evt
    except Exception as exc:  # noqa: BLE001  流断了也要能拿着已收的帧往下判
        print(f"  [WARN] 流读取异常：{type(exc).__name__}: {exc}")
    return ticks, terminal, time.time() - t0


# ---------- ① 回声服务 ----------
class _Echo(BaseHTTPRequestHandler):
    """被压目标：数请求数，并留下「收到的到底是什么报文」的取证。

    数目标侧的数是为了对账——引擎自报的 total 不能自己证自己。
    留报文是为了证「接口资产的 headers/params/body 真发出去了」：旧实现只发 method+url，
    而那种缺失不会报错，只会让被测接口回 4xx，看起来像"被测服务有问题"。
    """

    protocol_version = "HTTP/1.1"
    hits: dict[str, int] = {}
    seen_headers: set[str] = set()
    seen_bodies: set[str] = set()
    seen_paths: set[str] = set()
    # 逐请求报文（供场景取证：whoami 的 X-Auth 头值要逐请求看）。
    # 压测每秒几百请求、每请求留一份 dict，5 秒的量级内存毫无压力。
    received: list[dict] = []
    lock = threading.Lock()

    def _reply(self) -> None:
        length = int(self.headers.get("Content-Length") or 0)
        raw = self.rfile.read(length) if length else b""
        with _Echo.lock:
            key = f"{self.command} {self.path.split('?')[0]}"
            _Echo.hits[key] = _Echo.hits.get(key, 0) + 1
            _Echo.seen_paths.add(self.path)
            if self.headers.get("X-Prism-Perf"):
                _Echo.seen_headers.add(self.headers["X-Prism-Perf"])
            if raw:
                _Echo.seen_bodies.add(raw.decode("utf-8", "replace"))
            _Echo.received.append({"path": self.path, "headers": dict(self.headers)})
        # 登录路径回固定 token，供「提取器→变量→后续请求」链路取证：
        # /perf/whoami 收到的 X-Auth 头是不是 /perf/login 回的那个值，一眼可判。
        if self.path.startswith("/perf/login"):
            payload = b'{"ok":true,"token":"e2e-token-123"}'
        else:
            payload = b'{"ok":true}'
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)

    do_GET = do_POST = _reply

    def log_message(self, *a) -> None:  # 不刷屏
        pass


def echo_total() -> int:
    with _Echo.lock:
        return sum(_Echo.hits.values())


def main() -> int:  # noqa: C901
    srv = ThreadingHTTPServer(("127.0.0.1", ECHO_PORT), _Echo)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    print(f"回声服务已起：127.0.0.1:{ECHO_PORT}")

    status, body = call("POST", "/auth/login", {"username": "admin", "password": "admin123"})
    if status != 200:
        print(f"登录失败 {status}: {body}（后端 3088 起了吗）")
        return 1
    tok = body["access_token"]

    status, projects = call("GET", "/projects", tok=tok)
    plist = projects if isinstance(projects, list) else (projects or {}).get("items") or []
    if not plist:
        print("库里没有项目，无法取证")
        return 1
    pid = plist[0]["id"]

    api_ids: list[int] = []
    plan_id = group_id = rid = None
    try:
        # ---------- ② 造资产 → 建计划/线程组 ----------
        print("\n== ② 造接口资产 + 计划 + 线程组 ==")
        # 四个接口，各证一件事：
        #   GET ping    —— query params 真发出去（旧实现只发 method+url）；
        #   POST echo   —— 自定义头 + JSON 体真发出去；
        #   POST login  —— 提取器从响应取 token（场景五件套：变量链路的起点）；
        #   GET whoami  —— ${token} 渲染进请求头 + 断言（提取-变量-断言链路的终点）。
        # 权重：login/whoami 配 2，ping/echo 配 1——压完后回声侧计数比可判加权生效。
        wanted = [
            {
                "project_id": pid,
                "name": "取证 压测目标 GET（本机回声）",
                "method": "GET",
                "path": f"http://127.0.0.1:{ECHO_PORT}/perf/ping",
                "params": json.dumps([{"key": "probe", "value": "prism"}]),
            },
            {
                "project_id": pid,
                "name": "取证 压测目标 POST（带头和体）",
                "method": "POST",
                "path": f"http://127.0.0.1:{ECHO_PORT}/perf/echo",
                "headers": json.dumps([{"key": "X-Prism-Perf", "value": "gate"}]),
                "body": json.dumps({"from": "prism-perf-gate"}),
            },
            {
                "project_id": pid,
                "name": "取证 压测目标 登录（提取 token）",
                "method": "POST",
                "path": f"http://127.0.0.1:{ECHO_PORT}/perf/login",
                "extractors": json.dumps([
                    {"name": "token", "source": "body", "expr": "$.token"},
                ]),
            },
            {
                "project_id": pid,
                "name": "取证 压测目标 鉴权（断言+变量）",
                "method": "GET",
                "path": f"http://127.0.0.1:{ECHO_PORT}/perf/whoami",
                "headers": json.dumps([{"key": "X-Auth", "value": "${token}"}]),
                "assertions": json.dumps([
                    {"type": "contains", "expected": "ok"},
                ]),
            },
        ]
        for spec in wanted:
            status, api = call("POST", "/design/apis", spec, tok)
            if status == 200 and (api or {}).get("id"):
                api_ids.append(api["id"])
        ok("四个接口资产建好（含提取器与断言两件）", len(api_ids) == 4, str(api_ids))
        if len(api_ids) != 4:
            return 1

        status, res = call("POST", "/perf/plans", {"project_id": pid, "name": "取证 性能计划"}, tok)
        plan_id = ((res or {}).get("data") or {}).get("id")
        ok("性能计划建好", status == 200 and bool(plan_id), str(res)[:120])

        users, duration, spawn = 8, 5, 4
        # 权重 [1,1,2,2]：ping/echo 各 1/6，login/whoami 各 2/6
        status, res = call(
            "POST",
            f"/perf/plans/{plan_id}/groups",
            {"name": "取证 基准压测", "users": users, "spawn_rate": spawn,
             "duration_sec": duration, "api_ids": api_ids,
             "api_weights": [1, 1, 2, 2]},
            tok,
        )
        group_id = ((res or {}).get("data") or {}).get("id")
        ok("线程组建好（带权重）", status == 200 and bool(group_id), str(res)[:120])
        if not group_id:
            return 1

        # 线程组读回来：users/duration/spawn_rate/weights 别在往返里丢
        status, groups = call("GET", f"/perf/plans/{plan_id}/groups", tok=tok)
        g = next((x for x in ((groups or {}).get("data") or []) if x["id"] == group_id), {})
        ok("线程组参数原样读回（含权重数组）", g.get("users") == users and g.get("duration_sec") == duration
           and g.get("spawn_rate") == spawn and g.get("api_weights") == [1, 1, 2, 2],
           json.dumps(g, ensure_ascii=False))

        # ---------- ③ 压测：另起活性探针 ----------
        print(f"\n== ③ 压测 {users} 并发 × {duration}s（立案 → 订阅 SSE 逐秒帧；同时探后端还答不答）==")
        probe = {"ok": 0, "bad": 0, "worst_ms": 0.0}
        stop = threading.Event()

        def liveness() -> None:
            while not stop.is_set():
                t0 = time.time()
                st, _ = call("GET", "/perf/plans", tok=tok, timeout=8)
                cost = (time.time() - t0) * 1000
                probe["worst_ms"] = max(probe["worst_ms"], cost)
                probe["ok" if st == 200 else "bad"] += 1
                stop.wait(1.5)

        pt = threading.Thread(target=liveness, daemon=True)
        pt.start()

        echo_before = echo_total()
        t0 = time.time()
        status, run = call("POST", "/perf/run", {"group_id": group_id, "env_id": None}, tok, timeout=30)
        accepted_wall = time.time() - t0
        ok("立案立刻返回（同步时代这里要吊满整个 duration）",
           status == 200 and (run or {}).get("data", {}).get("status") == "running",
           f"{accepted_wall:.1f}s {str(run)[:160]}")
        if status != 200:
            stop.set()
            return 1
        data = (run or {}).get("data") or {}
        rid = data.get("result_id")

        # 实时帧是压测真正的负载窗口：订阅 SSE 到服务端收线（终帧后服务端会关闭流）
        ticks, terminal, stream_wall = stream_perf(tok, rid)
        stop.set()
        pt.join(timeout=10)

        print(f"  立案 {accepted_wall:.1f}s · 流历时 {stream_wall:.1f}s · tick {len(ticks)} 帧")
        print(f"  压测期间 GET /perf/plans：成功 {probe['ok']} 次 / 失败 {probe['bad']} 次"
              f" / 最慢 {probe['worst_ms']:.0f}ms")
        ok("压测期间其它接口照样答（后端没被 monkey_patch 冻住）",
           probe["ok"] > 0 and probe["bad"] == 0, f"ok={probe['ok']} bad={probe['bad']}")
        ok("收到了逐秒 tick（SSE 实时图的数据源）", len(ticks) > 0, f"{len(ticks)} 帧")
        ok("终帧是 done（订阅者靠它收线）", (terminal or {}).get("type") == "done",
           str((terminal or {}).get("type")))

        m = (terminal or {}).get("metrics") or {}
        print("  metrics: " + json.dumps(m, ensure_ascii=False))
        echo_hits = echo_total() - echo_before
        ok("tick 的累计口径与终态对得上（末帧 total ≤ 终态 total）",
           not ticks or (ticks[-1].get("total") or 0) <= (m.get("total") or 0),
           f"tick={ticks[-1].get('total') if ticks else '—'} vs total={m.get('total')}")

        ok("引擎报了名字", bool(m.get("engine")), str(m.get("engine")))
        # locust 装着就必须真用 locust；静默降级 httpx 属于「装了但零 import」那类偏移
        ok("装了 locust 就真用 locust（没静默降级）", m.get("engine") == "locust",
           f"engine={m.get('engine')} note={m.get('engine_note')}")
        ok("总请求数 > 0（真发出去了）", (m.get("total") or 0) > 0, str(m.get("total")))
        ok("事务处理速度 > 0", (m.get("tps") or 0) > 0, str(m.get("tps")))
        ok("平均响应时间 > 0", (m.get("avg_rt_ms") or 0) > 0, str(m.get("avg_rt_ms")))
        ok("并发量回报 = 真起来的并发数", m.get("concurrency") == users, str(m.get("concurrency")))
        ok("每秒启动进了指标（不再是死配置）", m.get("spawn_rate") == spawn, str(m.get("spawn_rate")))
        ok("加压 2s < 持续 5s，标为已跑完", m.get("ramp_incomplete") is False,
           f"ramp_sec={m.get('ramp_sec')} incomplete={m.get('ramp_incomplete')}")
        ok("错误率 0（回声服务全 200）", (m.get("error_rate") or 0) == 0, str(m.get("error_rate")))
        ok(f"持续时长贴近 {duration}s（不是空转）", duration - 1 <= (m.get("elapsed_sec") or 0) <= duration + 3,
           str(m.get("elapsed_sec")))
        # 引擎自报的数不能自己证自己：跟回声服务侧独立计数对账（±3% 容差给收尾时未计入的响应）
        drift = abs(echo_hits - (m.get("total") or 0)) / max(echo_hits, 1)
        ok("目标侧独立计数与引擎自报的 total 一致（±3%）", drift <= 0.03,
           f"回声侧 {echo_hits} vs 引擎 {m.get('total')}（偏差 {drift:.1%}）")
        ok("CPU 未配置采集端点时如实标注、不造假", m.get("cpu_used") is None and bool(m.get("cpu_source")),
           f"cpu_used={m.get('cpu_used')} cpu_source={m.get('cpu_source')}")

        # 目标侧报文取证：接口资产的 headers / params / body 有没有真发出去
        with _Echo.lock:
            hit_keys = dict(_Echo.hits)
            headers_seen = set(_Echo.seen_headers)
            bodies_seen = set(_Echo.seen_bodies)
            paths_seen = set(_Echo.seen_paths)
        print("  回声侧按端点计数：" + json.dumps(hit_keys, ensure_ascii=False))
        ok("四个接口都被压到（含登录/鉴权两件场景资产）",
           len([k for k, v in hit_keys.items() if v > 0]) == 4, str(list(hit_keys)))
        ok("接口资产的 query params 发到了目标",
           any("probe=prism" in p for p in paths_seen), str(list(paths_seen))[:160])
        ok("接口资产的自定义请求头发到了目标", "gate" in headers_seen, str(headers_seen))
        ok("接口资产的 JSON 请求体发到了目标",
           any("prism-perf-gate" in b for b in bodies_seen), str(list(bodies_seen))[:160])

        # ---------- ③b 场景五件套取证：提取→变量→断言→加权 ----------
        print("\n== ③b 场景取证（提取器/变量/断言/加权）==")
        ok("四个接口都被压到（含登录/鉴权两件场景资产）",
           len([k for k, v in hit_keys.items() if v > 0]) == 4, str(list(hit_keys)))
        with _Echo.lock:
            all_received = list(_Echo.received)
            whoami_hits = _Echo.hits.get("GET /perf/whoami", 0)
        ok("whoami 接口被压到（提取-变量链路跑过）", whoami_hits > 0, str(whoami_hits))
        auth_values = {
            r["headers"].get("X-Auth") for r in all_received
            if r["path"].startswith("/perf/whoami")
        }
        ok("登录接口提取的 token 渲染进了后续请求（X-Auth: e2e-token-123）",
           "e2e-token-123" in auth_values, str(sorted(v for v in auth_values if v)[:5]))
        ok("token 是登录后才有值的（不是模板字面量）", "${token}" not in auth_values,
           str(sorted(v for v in auth_values if v)[:5]))
        # 断言（contains ok）全过：错误率应为 0——断言参与了成功判定
        ok("断言全过时错误率为 0（断言参与了成功判定）", (m.get("error_rate") or 0) == 0,
           str(m.get("error_rate")))
        # 加权轮转：权重 [1,1,2,2] → (ping+echo):(login+whoami) ≈ 1:2（±40% 给轮转相位差）
        ping_n, echo_n = hit_keys.get("GET /perf/ping", 0), hit_keys.get("POST /perf/echo", 0)
        login_n, whoami_n = hit_keys.get("POST /perf/login", 0), hit_keys.get("GET /perf/whoami", 0)
        light, heavy = (ping_n + echo_n) / 2, (login_n + whoami_n) / 2
        ratio = heavy / light if light else 0
        ok(f"加权轮转流量比 ≈ 2:1（实测 {ratio:.2f}）", 1.2 <= ratio <= 2.8,
           json.dumps(hit_keys, ensure_ascii=False))
        # 高频错误榜：断言全过时没有失败样本，top_errors 应为空/缺省（诚实退化）
        print(f"  top_errors: {json.dumps(m.get('top_errors'), ensure_ascii=False)}")

        # ---------- ④ 事后从历史里读回来 ----------
        print("\n== ④ 压测历史（人事后看的那条路，从表里读）==")
        status, hist = call("GET", f"/perf/plans/{plan_id}/results", tok=tok)
        rows = (hist or {}).get("data") or []
        top = rows[0] if rows else {}
        print(f"  历史 {len(rows)} 条，最新：" + json.dumps(top, ensure_ascii=False)[:220])
        ok("历史里有刚才那次", len(rows) >= 1 and top.get("id") == data.get("result_id"),
           f"result_id={data.get('result_id')} vs 历史首条 {top.get('id')}")
        ok("历史里的 TPS 不是 0（整数列没把小数截成 0）", (top.get("tps") or 0) > 0, str(top.get("tps")))
        ok("历史里的错误率与即时响应同口径", float(top.get("error_rate") or 0) == float(m.get("error_rate") or 0),
           f"{top.get('error_rate')} vs {m.get('error_rate')}")
        ok("历史里的 metrics 明细读得回来", bool((top.get("metrics") or {}).get("engine")),
           str((top.get("metrics") or {}).get("engine")))

        # ---------- ⑤ 生成性能报告：时序数据真进了 metrics，HTML 真落盘 ----------
        print("\n== ⑤ 性能报告（时序图 + 分位/直方图/逐接口明细，随时可重画）==")
        rid = data.get("result_id")
        status, rep = call("POST", f"/perf/results/{rid}/report", {}, tok, timeout=30)
        rep_url = ((rep or {}).get("data") or {}).get("report_url")
        ok("报告接口返回可访问 URL", status == 200 and bool(rep_url), f"HTTP {status} {rep_url}")
        # 逐秒时序是报告的地基：summarize 只有拿到 start_ts 且样本带 ts 才建得出来，
        # 真跑一次必须落到非空——否则报告只能退化成「仅有汇总指标」。
        tl = m.get("timeline") or []
        ok("metrics 里有逐秒时序（summarize 落了 timeline）", len(tl) > 0, f"{len(tl)} 个采样点")
        ok("时序每点齐全（sec/rps/avg_rt_ms/errors/users）",
           bool(tl) and all({"sec", "rps", "avg_rt_ms", "errors", "users"} <= set(p) for p in tl),
           json.dumps(tl[0], ensure_ascii=False) if tl else "空")
        # 分位分布 / 延迟直方图 / 逐接口明细：把「几条曲线」补成能做分析的报告
        pcts = m.get("percentiles") or []
        ok("分位齐（P50/P90/P95/P99）",
           [p.get("label") for p in pcts] == ["P50", "P90", "P95", "P99"],
           json.dumps(pcts, ensure_ascii=False))
        p95_pct = next((p["ms"] for p in pcts if p.get("label") == "P95"), None)
        ok("P95 分位与汇总 p95_ms 同数（单点口径，不各写各的）", p95_pct == m.get("p95_ms"),
           f"分位P95={p95_pct} vs p95_ms={m.get('p95_ms')}")
        hist = m.get("latency_hist") or []
        ok("延迟直方图有分桶、计数之和=总请求",
           bool(hist) and sum(b.get("count", 0) for b in hist) == m.get("total"),
           f"{len(hist)} 桶 合计 {sum(b.get('count', 0) for b in hist)} vs total {m.get('total')}")
        per_api = m.get("per_api") or []
        ok("逐接口明细四行（四件接口资产都在）", len(per_api) == 4,
           json.dumps([r.get("name") for r in per_api], ensure_ascii=False))
        ok("逐接口计数之和=总请求", sum(r.get("count", 0) for r in per_api) == m.get("total"),
           f"{sum(r.get('count', 0) for r in per_api)} vs {m.get('total')}")
        rep_file = DB.parent / "reports_output" / "perf" / f"result-{rid}" / "report.html"
        ok("报告 HTML 落盘了", rep_file.exists(), str(rep_file))
        if rep_file.exists():
            rhtml = rep_file.read_text(encoding="utf-8")
            # 3 张时序 + 分位 + 直方图 = 5 张（回声全 200，无错误图）
            ok("报告画了时序图 + 分布图（≥5 张 SVG）", rhtml.count("<svg") >= 5,
               f"{rhtml.count('<svg')} 张")
            ok("报告含分位分布 / 延迟分布 / 逐接口明细",
               "响应时间分位" in rhtml and "延迟分布" in rhtml and "逐接口明细" in rhtml)
            # 与 native_report 同一条硬约束：报告要能下载/离线/转发，一个外链都不带。
            # 逐接口明细里接口名带 URL，render 时已剥掉 scheme，这条才不会破。
            ok("报告自包含（不引外链/CDN/脚本）",
               "http://" not in rhtml and "https://" not in rhtml and "<script" not in rhtml)

    finally:
        # ---------- 收尾 ----------
        print("\n== 收尾清理 ==")
        # 短超时：后端要是被压测那步冻住了，收尾不该再干等两分钟
        if plan_id:
            st, _ = call("DELETE", f"/perf/plans/{plan_id}", tok=tok, timeout=20)
            ok("计划（含线程组）删掉了", st == 200, f"HTTP {st}")
        for aid in api_ids:
            st, _ = call("DELETE", f"/design/apis/{aid}", tok=tok, timeout=20)
            ok(f"接口资产 #{aid} 删掉了", st == 200, f"HTTP {st}")
        if plan_id and DB.exists():
            try:
                con = sqlite3.connect(f"file:{DB}?mode=ro", uri=True)
                left = con.execute(
                    "select count(*) from perf_results where plan_id=?", (plan_id,)
                ).fetchone()[0]
                groups_left = con.execute(
                    "select count(*) from perf_thread_groups where plan_id=?", (plan_id,)
                ).fetchone()[0]
                con.close()
                # 造出来的每一样都要清干净：孤儿 perf_results 行界面按 plan_id 查所以
                # 看不见，但 SQLite 会复用 id，下一个撞上同 id 的计划会把它当自己的历史读出来。
                ok(f"perf_results 没留孤儿行（plan_id={plan_id}）", left == 0, f"残留 {left} 行")
                ok(f"perf_thread_groups 没留孤儿行（plan_id={plan_id}）", groups_left == 0,
                   f"残留 {groups_left} 行")
            except Exception as exc:  # noqa: BLE001
                ok("残留行统计跑通", False, str(exc))
        # 报告目录随压测结果一起清（delete_plan 里 purge_perf_report）：磁盘上不留孤儿报告
        # （SQLite 复用 id，孤儿报告会被下一个撞上同 id 的结果当成自己的读出来）。
        if rid is not None:
            rep_dir = DB.parent / "reports_output" / "perf" / f"result-{rid}"
            ok(f"报告目录随结果删掉了（result-{rid}）", not rep_dir.exists(), str(rep_dir))

    print("\n" + "=" * 64)
    print(f"{len(fail)} 项失败：\n  - " + "\n  - ".join(fail) if fail else "全部通过")
    return 1 if fail else 0


if __name__ == "__main__":
    raise SystemExit(main())
