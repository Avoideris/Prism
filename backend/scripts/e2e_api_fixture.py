"""接口夹具（§5.39）的真机取证：自带回声服务，验"只跑一次 + 变量隐式生效 + 自动清理"。

不是打桩：起一个真 HTTP 回声服务，让平台真的把请求发出去，然后数**回声服务收到了
什么**。夹具的核心卖点全是"次数"和"隐式"，这两样只能靠计数与请求头证明：

  1. 会话档夹具在 3 条用例的执行里 `/login` **恰好命中 1 次**
     —— 接口资产级前置（现有能力）在这里会命中 3 次，这就是两者的分界线。
  2. 三次回声请求带的是**同一个** token，且没有任何用例显式引用过登录接口
     —— 变量隐式生效；坏掉的形态是"变量表里有、请求头里没有"。
  3. 清理 SQL 真的执行了，且 `${token}` 渲染成了夹具提取的真值
     —— 用 sqlite 当被测库，跑完直接读那张表数行。
  4. 切成用例档后 `/login` 命中 **3 次** —— 反证第 1 条的 1 次来自作用域，不是巧合。
  5. 被夹具引用的接口 / 库连接删不掉（409），删掉夹具后又能删
     —— SQLite 的 ondelete 是死的，这层只能应用层拦。

只碰自己造的项目与自己造的 sqlite 文件，跑完即删。走 urllib + 空 ProxyHandler：
本机系统代理会把 127.0.0.1 也代走（回的 502 里写的却是目标地址），curl 有
--noproxy，Python 得自己关。

用法（后端已在 3088 跑）：python scripts/e2e_api_fixture.py
"""
from __future__ import annotations

import json
import sqlite3
import sys
import tempfile
import threading
import urllib.error
import urllib.request
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

BASE = "http://127.0.0.1:3088/api/v1"
ECHO_PORT = 3099
ECHO_BASE = f"http://127.0.0.1:{ECHO_PORT}"
OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))

TOKEN = f"tk-{uuid.uuid4().hex[:10]}"
hits: list[dict] = []


def call(method: str, path: str, body=None, token: str | None = None):
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(BASE + path, data=data, method=method)
    req.add_header("Content-Type", "application/json")
    if token:
        req.add_header("Authorization", f"Bearer {token}")
    try:
        with OPENER.open(req, timeout=120) as resp:
            return resp.status, json.loads(resp.read() or b"null")
    except urllib.error.HTTPError as e:
        raw = e.read()
        try:
            return e.code, json.loads(raw or b"null")
        except ValueError:
            return e.code, {"detail": raw.decode("utf-8", "replace")[:300]}


class EchoHandler(BaseHTTPRequestHandler):
    """记录每一次命中：路径 + Authorization。夹具的证据全在这两列里。"""

    def _handle(self):
        length = int(self.headers.get("Content-Length") or 0)
        if length:
            self.rfile.read(length)
        hits.append({"path": self.path, "auth": self.headers.get("Authorization")})
        payload = {"token": TOKEN} if self.path.startswith("/login") else {"ok": True}
        body = json.dumps(payload).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    do_GET = do_POST = _handle  # noqa: N815

    def log_message(self, *_args):  # 静音，别把控制台冲掉
        pass


def paths(prefix: str) -> list[dict]:
    return [h for h in hits if h["path"].startswith(prefix)]


def main() -> int:  # noqa: C901
    srv = ThreadingHTTPServer(("127.0.0.1", ECHO_PORT), EchoHandler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    print(f"回声服务 :{ECHO_PORT}    夹具将提取 token = {TOKEN}")

    status, payload = call("POST", "/auth/login", {"username": "admin", "password": "admin123"})
    if status != 200:
        print(f"登录失败 {status}: {payload}")
        return 1
    tok = payload["access_token"]

    # 被测库：一个临时 sqlite 文件。两行数据——一行该被清掉、一行必须留下，
    # 只断"清理跑了"是不够的，清理把整表打空同样能让第一条通过。
    db_path = Path(tempfile.gettempdir()) / f"prism_fixture_e2e_{uuid.uuid4().hex[:8]}.db"
    with sqlite3.connect(db_path) as raw:
        raw.execute("CREATE TABLE orders (id TEXT)")
        raw.executemany("INSERT INTO orders VALUES (?)", [(TOKEN,), ("keep-me",)])
    print(f"被测库 {db_path}（预置 2 行：{TOKEN} / keep-me）")

    checks: list[tuple[str, bool, str]] = []
    status, proj = call(
        "POST", "/projects", {"name": "【自检】接口夹具_临时", "description": "自检后即删"}, tok
    )
    if status != 200:
        print(f"建项目失败 {status}: {proj}")
        return 1
    pid = proj["id"]
    print(f"临时项目 id={pid}")

    fx_id = conn_id = None
    try:
        # ---- 环境 base_url 指向回声服务；库连接指向那个临时 sqlite ----
        _s, env = call("POST", f"/projects/{pid}/environments",
                       {"name": "自检回声", "base_url": ECHO_BASE}, tok)
        status, conn = call("POST", "/config/db-connections", {
            "project_id": pid, "name": "自检被测库", "dialect": "sqlite",
            "host": "127.0.0.1", "port": 0, "username": "u", "password": "p",
            "database": db_path.as_posix(),
        }, tok)
        if status != 200:
            print(f"建库连接失败 {status}: {conn}")
            return 1
        conn_id = conn["id"]

        # ---- 接口：登录（带提取器）+ 回声（请求头引用 ${token}）----
        # 关键：回声接口引用 ${token}，但**没有任何用例引用登录接口**。
        # token 只可能来自夹具，所以"请求头里有 Bearer <token>"本身就是隐式生效的证据。
        _s, login_api = call("POST", "/design/apis", {
            "project_id": pid, "name": "自检登录", "method": "POST", "path": "/login",
            "extractors": json.dumps(
                [{"name": "token", "source": "body", "expr": "$.token", "scope": "global"}]
            ),
            "assertions": json.dumps([{"type": "status_code", "expected": 200}]),
        }, tok)
        _s, echo_api = call("POST", "/design/apis", {
            "project_id": pid, "name": "自检回声", "method": "GET", "path": "/echo",
            "headers": json.dumps([{"key": "Authorization", "value": "Bearer ${token}"}]),
            "assertions": json.dumps([{"type": "status_code", "expected": 200}]),
        }, tok)
        print(f"接口 登录={login_api['id']} 回声={echo_api['id']}")

        case_ids = []
        for i in (1, 2, 3):
            _s, case = call("POST", "/design/cases", {
                "project_id": pid, "name": f"自检用例{i}", "case_type": "api",
                "api_steps": json.dumps([{"title": "回声", "api_id": echo_api["id"]}]),
            }, tok)
            case_ids.append(case["id"])
        print(f"用例 {case_ids}（都只引用回声接口，谁也没引用登录接口）")

        # ---- 夹具：会话档，setup=登录接口，teardown=清理 SQL（引用夹具自己提的 token）----
        status, fx = call("POST", "/design/api-fixtures", {
            "project_id": pid, "name": "自检登录夹具", "scope": "session",
            "setup_kind": "api", "setup_api_id": login_api["id"],
            "teardown_kind": "sql",
            "teardown_script": "DELETE FROM orders WHERE id = '${token}'",
            "teardown_db_conn_id": conn_id,
        }, tok)
        if status != 200:
            print(f"建夹具失败 {status}: {fx}")
            return 1
        fx_id = fx["id"]
        print(f"夹具 id={fx_id} scope=session\n")

        # ================= 第一轮：会话档 =================
        hits.clear()
        status, out = call("POST", "/execution/run", {
            "name": "自检 接口夹具（会话档）", "case_ids": case_ids, "env_id": env["id"],
        }, tok)
        data = (out or {}).get("data") or {}
        results = data.get("results") or []
        notes = data.get("notes") or []
        logins, echoes = paths("/login"), paths("/echo")
        print(f"第一轮 {status}: 通过={data.get('passed')} 失败={data.get('failed')} "
              f"引擎={data.get('engine')}")
        print(f"    回声服务收到 {len(hits)} 个请求：/login × {len(logins)}、/echo × {len(echoes)}")
        for h in echoes:
            print(f"        /echo  Authorization = {h['auth']}")
        for n in notes:
            print(f"    提示: {n}")

        checks += [
            ("三条用例全通过", data.get("passed") == 3 and data.get("failed") == 0,
             json.dumps([r.get("status") for r in results])),
            # 这条是夹具与「接口资产级前置」的分界线：后者在这里会命中 3 次
            ("会话档：/login 恰好命中 1 次", len(logins) == 1, f"{len(logins)} 次"),
            ("三条用例都真的发出去了", len(echoes) == 3, f"{len(echoes)} 次"),
            ("三次回声都带上了夹具提取的 token（隐式生效）",
             len(echoes) == 3 and all(h["auth"] == f"Bearer {TOKEN}" for h in echoes),
             json.dumps([h["auth"] for h in echoes])),
            ("计划提示里点明了装载几个夹具",
             any("装载" in str(n) and "夹具" in str(n) for n in notes), json.dumps(notes, ensure_ascii=False)),
        ]

        # ---- 清理 SQL：库里该少的少了、该留的还在 ----
        with sqlite3.connect(db_path) as raw:
            left = sorted(r[0] for r in raw.execute("SELECT id FROM orders"))
        print(f"    被测库剩余行: {left}")
        checks += [
            ("清理 SQL 真的执行了，且 ${token} 渲染成了夹具提的真值",
             TOKEN not in left, f"剩余 {left}"),
            ("清理没有越界打空整表", "keep-me" in left, f"剩余 {left}"),
        ]

        # ================= 第二轮：切成用例档，反证 1 次不是巧合 =================
        status, _ = call("PUT", f"/design/api-fixtures/{fx_id}", {"scope": "case"}, tok)
        hits.clear()
        status, out2 = call("POST", "/execution/run", {
            "name": "自检 接口夹具（用例档）", "case_ids": case_ids, "env_id": env["id"],
        }, tok)
        data2 = (out2 or {}).get("data") or {}
        logins2, echoes2 = paths("/login"), paths("/echo")
        print(f"\n第二轮（用例档）{status}: 通过={data2.get('passed')} 失败={data2.get('failed')}")
        print(f"    /login × {len(logins2)}、/echo × {len(echoes2)}")
        checks += [
            ("用例档：/login 每条用例各命中 1 次（共 3 次）", len(logins2) == 3, f"{len(logins2)} 次"),
            ("用例档下三条用例仍全通过", data2.get("passed") == 3, f"passed={data2.get('passed')}"),
        ]

        # ================= 引用守卫 =================
        status, refused_api = call("DELETE", f"/design/apis/{login_api['id']}", token=tok)
        status2, refused_conn = call("DELETE", f"/config/db-connections/{conn_id}", token=tok)
        print(f"\n删被引用的接口: HTTP {status} {json.dumps(refused_api, ensure_ascii=False)[:160]}")
        print(f"删被引用的库连接: HTTP {status2} {json.dumps(refused_conn, ensure_ascii=False)[:160]}")
        checks += [
            ("被夹具引用的接口删不掉（409）", status == 409, f"HTTP {status}"),
            ("拒绝时点名了是哪个夹具在引用",
             "自检登录夹具" in json.dumps(refused_api, ensure_ascii=False),
             json.dumps(refused_api, ensure_ascii=False)[:200]),
            ("被夹具引用的库连接删不掉（409）", status2 == 409, f"HTTP {status2}"),
            ("拒绝时点名了是哪个夹具在引用（库连接）",
             "自检登录夹具" in json.dumps(refused_conn, ensure_ascii=False),
             json.dumps(refused_conn, ensure_ascii=False)[:200]),
        ]

        status, _ = call("DELETE", f"/design/api-fixtures/{fx_id}", token=tok)
        fx_id = None
        status2, _ = call("DELETE", f"/design/apis/{login_api['id']}", token=tok)
        status3, _ = call("DELETE", f"/config/db-connections/{conn_id}", token=tok)
        conn_id = None
        checks += [
            ("删掉夹具后接口能删了（守卫没把功能锁死）", status2 == 200, f"HTTP {status2}"),
            ("删掉夹具后库连接能删了", status3 == 200, f"HTTP {status3}"),
        ]
    finally:
        if fx_id:
            call("DELETE", f"/design/api-fixtures/{fx_id}", token=tok)
        status, _ = call("DELETE", f"/projects/{pid}", token=tok)
        checks.append(("临时项目已删除", status == 200, f"HTTP {status}"))
        srv.shutdown()
        try:
            db_path.unlink()
        except OSError:
            pass

    print()
    passed = True
    for name, good, detail in checks:
        print(("  [OK] " if good else "  [!!] ") + name + (f" —— {detail}" if detail and not good else ""))
        passed = passed and good
    print("\n自检" + ("通过" if passed else "未通过"))
    return 0 if passed else 1


if __name__ == "__main__":
    sys.exit(main())
