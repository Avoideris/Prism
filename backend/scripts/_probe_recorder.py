"""录制会话探针：走真 API 起录制，逐秒读状态端点，再 stop。

用于「点击录制后浏览器自动关闭」的取证与回归：
- `status` 若在几秒内变 `stopped` 且带 `error`，就是录制进程自己退了（环境问题，日志尾巴已带回）；
- `script_ready` 变 true 说明 codegen 已写出脚本；
- stop 之后应当既拿到用例、也不留孤儿 Chromium。

用法（后端在 3088）：python scripts/_probe_recorder.py [观测秒数]
"""
from __future__ import annotations

import json
import sys
import time
import urllib.error
import urllib.request

API = "http://127.0.0.1:3088/api/v1"


def call(method: str, path: str, body: dict | None = None, token: str | None = None):
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(API + path, data=data, method=method)
    req.add_header("Content-Type", "application/json")
    if token:
        req.add_header("Authorization", f"Bearer {token}")
    try:
        with urllib.request.urlopen(req, timeout=60) as resp:
            return json.loads(resp.read().decode() or "null")
    except urllib.error.HTTPError as exc:
        return {"__http__": exc.code, "body": exc.read().decode()[:300]}


def main() -> None:
    watch = int(sys.argv[1]) if len(sys.argv) > 1 else 8
    token = call("POST", "/auth/login", {"username": "admin", "password": "admin123"})["access_token"]
    project_id = call("GET", "/projects", token=token)[0]["id"]

    started = call(
        "POST",
        "/design/recordings/start",
        {"project_id": project_id, "name": "录制探针", "url": "https://example.com"},
        token,
    )
    print(f"start code={started.get('code')} message={started.get('message')}")
    rid = (started.get("data") or {}).get("id")
    if not rid:
        raise SystemExit("启动失败（上面的 message 就是原因）")

    for i in range(1, watch + 1):
        time.sleep(1)
        info = (call("GET", f"/design/recordings/{rid}", token=token) or {}).get("data") or {}
        print(
            f"t={i:2d}s status={info.get('status')!r:12} script_ready={info.get('script_ready')} "
            f"exit_code={info.get('exit_code')} error={(info.get('error') or '')[:200]!r}"
        )
        if info.get("status") == "stopped":
            print("→ 录制进程自己退出了，这就是「浏览器自动关闭」")
            break

    stopped = call("POST", f"/design/recordings/{rid}/stop", {}, token)
    print(f"stop code={stopped.get('code')} message={stopped.get('message')}")


if __name__ == "__main__":
    main()
