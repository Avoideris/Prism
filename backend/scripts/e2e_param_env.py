"""§3.7 参数化数据驱动 + §3.6 环境 headers 注入的真实 E2E 取证。

不是单测打桩：走真 HTTP 打真后端（3088），建真数据、真执行、真回收。
用例打的目标是后端自己的 /health（免鉴权 GET），环境 base_url 也指向它，
所以能同时验证「环境 headers 上线」与「param 数据集展开成多次执行」。

用法（后端在 3088）：python scripts/e2e_param_env.py
"""
from __future__ import annotations

import json
import urllib.error
import urllib.request

BASE = "http://127.0.0.1:3088"
API = f"{BASE}/api/v1"


def call(method: str, path: str, body: dict | None = None, token: str | None = None):
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(API + path, data=data, method=method)
    req.add_header("Content-Type", "application/json")
    if token:
        req.add_header("Authorization", f"Bearer {token}")
    try:
        with urllib.request.urlopen(req, timeout=120) as resp:
            raw = resp.read().decode()
    except urllib.error.HTTPError as exc:
        raise SystemExit(f"{method} {path} → {exc.code}: {exc.read().decode()[:400]}") from exc
    return json.loads(raw) if raw else None


def main() -> None:
    token = call("POST", "/auth/login", {"username": "admin", "password": "admin123"})["access_token"]
    project_id = call("GET", "/projects", token=token)[0]["id"]
    print(f"project_id={project_id}")

    created: dict[str, int] = {}
    try:
        # 参数化数据集：3 行，每行一个 q 值
        var = call(
            "POST",
            "/config/variables",
            {
                "project_id": project_id,
                "name": "e2e_ds",
                "scope": "param",
                "value": json.dumps([{"e2e_q": "a"}, {"e2e_q": "b"}, {"e2e_q": "c"}]),
                "description": "E2E 参数化取证",
            },
            token,
        )
        created["var"] = var["id"]

        # 环境：base_url 指向后端自己，headers 带一个自定义头（值里用 ${var} 验渲染）
        env = call(
            "POST",
            f"/projects/{project_id}/environments",
            {
                "name": "E2E 本机",
                "base_url": BASE,
                "headers": json.dumps({"X-E2E-Env": "on", "X-E2E-Q": "${e2e_q}"}),
            },
            token,
        )
        created["env"] = env["id"]

        # 用例：URL 引用 ${e2e_q} → 应被数据集驱动展开 3 次
        case = call(
            "POST",
            "/design/cases",
            {
                "project_id": project_id,
                "name": "E2E 参数化健康检查",
                "case_type": "api",
                "method": "GET",
                "url": "/health?q=${e2e_q}",
                "assertions": json.dumps([{"type": "status_code", "expected": 200}]),
            },
            token,
        )
        created["case"] = case["id"]

        out = call(
            "POST",
            "/execution/run",
            {"name": "E2E 参数化", "case_ids": [case["id"]], "env_id": env["id"]},
            token,
        )["data"]

        print(json.dumps({k: out[k] for k in ("total", "passed", "failed", "notes")},
                         ensure_ascii=False, indent=2))
        for r in out["results"]:
            sent = (r["steps"][0] or {}).get("request", {})
            print(f'  {r["status"]:7} {r["name"]}  url={sent.get("url")}  '
                  f'X-E2E-Env={sent.get("headers", {}).get("X-E2E-Env")}  '
                  f'X-E2E-Q={sent.get("headers", {}).get("X-E2E-Q")}')

        assert out["total"] == 3, f"应展开为 3 次执行，实际 {out['total']}"
        assert out["passed"] == 3, f"3 次都该通过，实际 passed={out['passed']}"
        urls = [r["steps"][0]["request"]["url"] for r in out["results"]]
        assert urls == [f"{BASE}/health?q={v}" for v in ("a", "b", "c")], urls
        heads = [r["steps"][0]["request"]["headers"] for r in out["results"]]
        assert all(h.get("X-E2E-Env") == "on" for h in heads), heads
        assert [h.get("X-E2E-Q") for h in heads] == ["a", "b", "c"], heads
        assert out["notes"] and "展开为 3 次执行" in out["notes"][0], out["notes"]
        print("\nOK：环境 headers 已注入（含 ${var} 渲染）+ 参数化数据集驱动 3 次执行")
    finally:
        # 逐个独立回收：任一条 404/失败都不该让其余脏数据留在库里
        for path in (
            f"/design/cases/{created['case']}" if "case" in created else None,
            f"/projects/environments/{created['env']}" if "env" in created else None,
            f"/config/variables/{created['var']}" if "var" in created else None,
        ):
            if not path:
                continue
            try:
                call("DELETE", path, token=token)
            except SystemExit as exc:
                print("清理失败:", exc)
        print("清理完成:", created)


if __name__ == "__main__":
    main()
