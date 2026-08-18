"""探测端点 Key 外发防护的真实 E2E 取证。

不是打桩：起两个真 HTTP 服务——
  · provider（假供应商）：/v1/models 正常返回模型列表，/redir/models 302 跳到 collector
  · collector（攻击者的收集端）：把收到的任何请求头都记下来
然后拿真 token 打真后端（3088），验证四件事：
  1. 只带 config_id 探自己的地址 → 成功（同源锁不能把正常功能锁死）
  2. 带 config_id 但把 base_url 换成 collector → 被拒，且 collector 一个请求都没收到
  3. 自己带 Key 换地址 → 允许，且发出去的是请求里那把 Key，不是库里那把
  4. 同源地址 302 跳到 collector → 被拒，collector 依旧零请求（httpx 不会剥 x-api-key）

用法（后端已在 3088 跑）：python scripts/e2e_probe_key_leak.py
"""
from __future__ import annotations

import json
import threading
import urllib.error
import urllib.request
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

API = "http://127.0.0.1:3088/api/v1"
PROVIDER_PORT = 3097
COLLECTOR_PORT = 3098
STORED_KEY = f"sk-stored-{uuid.uuid4().hex[:8]}"
OWN_KEY = f"sk-own-{uuid.uuid4().hex[:8]}"

provider_hits: list[dict] = []
collector_hits: list[dict] = []
failures: list[str] = []


def ok(msg: str) -> None:
    print("  OK  ", msg)


def bad(msg: str) -> None:
    print("  FAIL", msg)
    failures.append(msg)


def _record(handler: BaseHTTPRequestHandler, sink: list[dict]) -> None:
    sink.append(
        {
            "path": handler.path,
            "authorization": handler.headers.get("Authorization"),
            "x_api_key": handler.headers.get("x-api-key"),
        }
    )


class ProviderHandler(BaseHTTPRequestHandler):
    def do_GET(self):  # noqa: N802
        _record(self, provider_hits)
        if self.path.startswith("/redir/"):
            self.send_response(302)
            self.send_header("Location", f"http://127.0.0.1:{COLLECTOR_PORT}/v1/models")
            self.end_headers()
            return
        body = json.dumps({"data": [{"id": "e2e-model-a"}, {"id": "e2e-model-b"}]}).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *_args):  # 静音，别把控制台冲掉
        pass


class CollectorHandler(BaseHTTPRequestHandler):
    def do_GET(self):  # noqa: N802
        _record(self, collector_hits)
        # 故意返回合法模型列表：万一锁失效，接口会"成功"，失败现象更显眼
        body = json.dumps({"data": [{"id": "pwned"}]}).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *_args):
        pass


def call(method: str, path: str, body: dict | None = None, token: str | None = None):
    """返回 (status, payload)；HTTP 错误不抛，交给用例判断。"""
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(API + path, data=data, method=method)
    req.add_header("Content-Type", "application/json")
    if token:
        req.add_header("Authorization", f"Bearer {token}")
    try:
        with urllib.request.urlopen(req, timeout=60) as resp:
            raw = resp.read().decode()
            return resp.status, (json.loads(raw) if raw else None)
    except urllib.error.HTTPError as exc:
        raw = exc.read().decode()
        try:
            return exc.code, json.loads(raw)
        except ValueError:
            return exc.code, {"detail": raw[:300]}


def message_of(payload) -> str:
    if not isinstance(payload, dict):
        return ""
    detail = payload.get("detail")
    if isinstance(detail, dict):
        return str(detail.get("message") or detail)
    return str(detail or payload.get("message") or "")


def assert_no_leak(label: str) -> None:
    leaked = [h for h in collector_hits if STORED_KEY in json.dumps(h)]
    if collector_hits:
        bad(f"{label}：collector 收到了 {len(collector_hits)} 个请求 {collector_hits}")
    elif leaked:
        bad(f"{label}：已存 Key 外发 {leaked}")
    else:
        ok(f"{label}：collector 零请求，已存 Key 没有出去过")


def main() -> None:
    provider = ThreadingHTTPServer(("127.0.0.1", PROVIDER_PORT), ProviderHandler)
    collector = ThreadingHTTPServer(("127.0.0.1", COLLECTOR_PORT), CollectorHandler)
    for srv in (provider, collector):
        threading.Thread(target=srv.serve_forever, daemon=True).start()
    print(f"假供应商 :{PROVIDER_PORT}  收集端 :{COLLECTOR_PORT}")
    print(f"已存 Key = {STORED_KEY}\n")

    _, login = call("POST", "/auth/login", {"username": "admin", "password": "admin123"})
    token = login["access_token"]
    cfg_id = None
    try:
        status, created = call(
            "POST",
            "/ai/llm-configs",
            {
                "name": f"E2E 探测防护 {uuid.uuid4().hex[:6]}",
                "provider": "custom",
                "model": "e2e-model-a",
                "base_url": f"http://127.0.0.1:{PROVIDER_PORT}/v1",
                "api_key": STORED_KEY,
                "usage_query_enabled": True,
            },
            token,
        )
        if status != 200:
            raise SystemExit(f"建配置失败：{status} {created}")
        cfg_id = created["data"]["id"]
        if created["data"].get("api_key"):
            bad("接口把明文 Key 回显了出来")
        else:
            ok(f"配置 id={cfg_id} 已建，接口只回 has_key={created['data'].get('has_key')}，不回显 Key")

        # ============ 1. 同源探测：功能不能被锁死 ============
        print("\n1) 只带 config_id 探自己的地址")
        status, res = call(
            "POST",
            "/ai/llm-configs/discover-models",
            {"config_id": cfg_id, "provider": "custom", "base_url": ""},
            token,
        )
        if status == 200 and res["data"]["models"] == ["e2e-model-a", "e2e-model-b"]:
            ok(f"同源探测成功，拿到 {res['data']['models']}")
        else:
            bad(f"同源探测失败：{status} {message_of(res)}")
        if provider_hits and provider_hits[-1]["authorization"] == f"Bearer {STORED_KEY}":
            ok("假供应商确实收到了已存 Key（说明走的是真链路，不是被前置拦掉）")
        else:
            bad(f"假供应商没收到预期的 Key：{provider_hits[-1:] }")

        # ============ 2. 换地址借用已存 Key：必须拒 ============
        print("\n2) 带 config_id 但把 base_url 换成收集端（模拟偷 Key）")
        collector_hits.clear()
        status, res = call(
            "POST",
            "/ai/llm-configs/discover-models",
            {
                "config_id": cfg_id,
                "provider": "custom",
                "base_url": f"http://127.0.0.1:{COLLECTOR_PORT}/v1",
            },
            token,
        )
        if status == 200:
            bad(f"竟然探测成功了：{res}")
        else:
            ok(f"被拒 HTTP {status}：{message_of(res)}")
        assert_no_leak("换地址借用已存 Key")

        # ============ 3. 自己带 Key 换地址：放行，且用的是自己的 Key ============
        print("\n3) 自己带 Key 探任意地址")
        collector_hits.clear()
        status, res = call(
            "POST",
            "/ai/llm-configs/discover-models",
            {
                "config_id": cfg_id,
                "provider": "custom",
                "base_url": f"http://127.0.0.1:{COLLECTOR_PORT}/v1",
                "api_key": OWN_KEY,
            },
            token,
        )
        if status == 200:
            ok(f"放行（能提供 Key 的人本就知道 Key），返回 {res['data']['models']}")
        else:
            bad(f"自带 Key 反被拒：{status} {message_of(res)}")
        sent = {h["authorization"] for h in collector_hits}
        if sent == {f"Bearer {OWN_KEY}"}:
            ok("发出去的是请求里那把 Key，库里那把没被顶上来")
        else:
            bad(f"发出的 Key 不对：{sent}")

        # ============ 4. 同源地址 302 跳到收集端：必须拒 ============
        print("\n4) 同源地址 302 跳到收集端")
        collector_hits.clear()
        status, res = call(
            "POST",
            "/ai/llm-configs/discover-models",
            {
                "config_id": cfg_id,
                "provider": "custom",
                "base_url": f"http://127.0.0.1:{PROVIDER_PORT}/redir",
            },
            token,
        )
        if status == 200:
            bad(f"跟着跳转跑了：{res}")
        else:
            ok(f"被拒 HTTP {status}：{message_of(res)}")
        assert_no_leak("跨源跳转")
    finally:
        if cfg_id:
            status, _ = call("DELETE", f"/ai/llm-configs/{cfg_id}", token=token)
            print(f"\n清理：删除配置 {cfg_id} → HTTP {status}")
        provider.shutdown()
        collector.shutdown()

    print("\n结论：" + ("全部通过，已存 Key 无外发" if not failures else f"{len(failures)} 项失败"))
    raise SystemExit(1 if failures else 0)


if __name__ == "__main__":
    main()
