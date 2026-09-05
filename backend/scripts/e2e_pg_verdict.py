"""「库名留空 + 默认库都不存在」判成功（§5.39 D-5）的真机取证。

不是打桩：起一个**只说一句话的假 PostgreSQL**——把握手接住，然后按 PG 线协议回一条
`3D000 database "..." does not exist` 的 ErrorResponse。于是真 psycopg2 真解析、真抛出
那个错误，平台走的是完整的那条路（TCP 分层探测 → 候选默认库依次试 → 结论）。

为什么值得单独跑一遍真机：这条改的是**结论的颜色**。单测能证明函数返回 ok=True，
证明不了 3088 上那个进程有没有热重载到、`/config/db-connections/{id}/test` 有没有把
`ok` 和 `note` 一起透出来。

断言（四条，缺一条都能让"绿"是假的）：
  1. 库名留空 → `ok=true`，且 message 里带**下一步该做什么**（「请填写实际库名」）
  2. 试过哪些候选库 + 原始报错在 `note` 里（诊断细节不占 message 那两三行）
  3. **填了库名**的同一条错误照旧 `ok=false` —— 新分支没顺手把真配错漂白
  4. 假库在候选表上恰好被握手 **2 次**（postgres、template1）—— 证明确实逐个试过，
     而不是碰巧在第一个上短路

只造一条临时库连接，跑完即删。走 urllib + 空 ProxyHandler：本机系统代理会把 127.0.0.1
也代走（回的 502 里写的却是目标地址），curl 有 --noproxy，Python 得自己关。

用法（后端已在 3088 跑）：python scripts/e2e_pg_verdict.py
"""
from __future__ import annotations

import json
import socket
import socketserver
import struct
import threading
import urllib.error
import urllib.request

BASE = "http://127.0.0.1:3088/api/v1"
OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))

SSL_REQUEST_CODE = 80877103  # libpq 的 sslmode=prefer 会先来这一发
handshakes: list[str] = []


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


def _error_response(dbname: str) -> bytes:
    """PG 线协议的 ErrorResponse：'E' + int32 长度 + 若干 (字段码, 值\\0) + '\\0'。

    字段码取最少的三个：S 严重级、C SQLSTATE、M 人读消息。psycopg2 认 C=3D000
    并把 M 原样放进异常字符串，平台的 `_is_missing_database_error` 匹配的就是它。
    """
    fields = b"".join(
        code + text.encode() + b"\x00"
        for code, text in (
            (b"S", "FATAL"),
            (b"C", "3D000"),
            (b"M", f'database "{dbname}" does not exist'),
        )
    )
    payload = fields + b"\x00"
    return b"E" + struct.pack("!I", len(payload) + 4) + payload


class FakePG(socketserver.BaseRequestHandler):
    def handle(self) -> None:
        sock: socket.socket = self.request
        sock.settimeout(5)
        try:
            head = sock.recv(8)
        except OSError:
            return
        if len(head) < 8:
            # 平台的 TCP 分层探测只是连上就关，什么都不发。这一发不算握手。
            return
        length, code = struct.unpack("!II", head)
        if code == SSL_REQUEST_CODE:
            sock.sendall(b"N")  # 不支持 SSL，libpq 会退回明文继续
            try:
                head = sock.recv(8)
            except OSError:
                return
            if len(head) < 8:
                return
            length = struct.unpack("!I", head[:4])[0]
            rest = head[4:]
        else:
            rest = head[4:]
        # 启动包 = int32 长度 + int32 协议版本 + "key\0value\0...\0"。
        # 协议版本那 4 个字节里**本身就有 \0**（0x0003_0000），忘了跳过就会把 split
        # 错开一位，于是 database 永远解析不出来（症状是握手次数对、库名全是 "?"）。
        while len(rest) < length - 4:
            chunk = sock.recv(length - 4 - len(rest))
            if not chunk:
                break
            rest += chunk
        parts = rest[4:].split(b"\x00")
        params = {
            parts[i].decode("utf-8", "replace"): parts[i + 1].decode("utf-8", "replace")
            for i in range(0, len(parts) - 1, 2)
            if parts[i]
        }
        dbname = params.get("database") or params.get("user") or "?"
        handshakes.append(dbname)
        sock.sendall(_error_response(dbname))


class Server(socketserver.ThreadingTCPServer):
    allow_reuse_address = True
    daemon_threads = True


def main() -> int:
    srv = Server(("127.0.0.1", 0), FakePG)
    port = srv.server_address[1]
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    print(f"假 PostgreSQL :{port}（只回 3D000 database does not exist）")

    status, payload = call("POST", "/auth/login", {"username": "admin", "password": "admin123"})
    if status != 200:
        print(f"登录失败 {status}: {payload}")
        return 1
    tok = payload["access_token"]

    checks: list[tuple[str, bool, str]] = []
    conn_id = None
    status, proj = call(
        "POST", "/projects", {"name": "【自检】假PG判定_临时", "description": "自检后即删"}, tok
    )
    if status != 200:
        print(f"建项目失败 {status}: {proj}")
        return 1
    pid = proj["id"]
    try:
        status, conn = call("POST", "/config/db-connections", {
            "project_id": pid, "name": "【自检】假PG_临时", "dialect": "postgresql",
            "host": "127.0.0.1", "port": port, "username": "u", "password": "p",
            "database": "",
        }, tok)
        if status != 200:
            print(f"建库连接失败 {status}: {conn}")
            return 1
        conn_id = conn["id"]

        handshakes.clear()
        status, res = call("POST", f"/config/db-connections/{conn_id}/test", token=tok)
        # 端点的信封：结论在 message（顶层），ok/note 在 data.reachable / data.note。
        # 直接读顶层 ok 会永远拿到 None——那种"断言恒 falsy"正是本仓踩过的静默跳过形态。
        data = res.get("data") or {}
        print(f"\n库名留空 → HTTP {status}")
        print(f"  reachable = {data.get('reachable')}")
        print(f"  message   = {res.get('message')}")
        print(f"  note      = {data.get('note')}")
        print(f"  握手 {len(handshakes)} 次：{handshakes}")

        msg, note = res.get("message") or "", data.get("note") or ""
        checks += [
            ("库名留空 + 默认库都不存在 → 判成功", data.get("reachable") is True,
             f"reachable={data.get('reachable')}"),
            ("message 里写了下一步要做什么", "请填写实际库名" in msg, msg[:60]),
            ("候选库清单降到 note", "postgres/template1" in note, note[:80]),
            ("原始报错留在 note 里备查", "does not exist" in note, note[:80]),
            ("两个候选库都真试过", handshakes == ["postgres", "template1"], str(handshakes)),
        ]

        # ---- 反证：填了库名的同一条错误必须照旧红 ----
        call("PUT", f"/config/db-connections/{conn_id}", {
            "project_id": pid, "name": "【自检】假PG_临时", "dialect": "postgresql",
            "host": "127.0.0.1", "port": port, "username": "u", "password": "p",
            "database": "biz_real",
        }, tok)
        handshakes.clear()
        status, res2 = call("POST", f"/config/db-connections/{conn_id}/test", token=tok)
        data2 = res2.get("data") or {}
        msg2 = res2.get("message") or ""
        print(f"\n填了库名 biz_real → reachable={data2.get('reachable')}")
        print(f"  message = {msg2[:160]}")
        print(f"  握手 {len(handshakes)} 次：{handshakes}")
        checks += [
            ("填了库名的「库不存在」照旧判失败", data2.get("reachable") is False,
             f"reachable={data2.get('reachable')}"),
            ("失败信息里点出是哪个库", "biz_real" in msg2, msg2[:60]),
            ("填了库名就只试它，不再试默认库", handshakes == ["biz_real"], str(handshakes)),
        ]
    finally:
        if conn_id is not None:
            call("DELETE", f"/config/db-connections/{conn_id}", token=tok)
        call("DELETE", f"/projects/{pid}", token=tok)
        srv.shutdown()

    print()
    bad = 0
    for name, ok, detail in checks:
        print(f"  {'[OK]' if ok else '[FAIL]'} {name}" + ("" if ok else f"    实际：{detail}"))
        bad += 0 if ok else 1
    print("\n全部通过" if not bad else f"\n{bad} 条未通过")
    return 0 if not bad else 1


if __name__ == "__main__":
    raise SystemExit(main())
