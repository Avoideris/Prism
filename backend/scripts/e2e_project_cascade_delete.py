"""删项目级联的真机自检：造一个临时项目 → 读预览 → 删 → 核对。

只碰自己造的项目，绝不动现存数据。走 urllib + 空 ProxyHandler：本机系统代理会把
127.0.0.1 也代走（回的 502 里写的却是目标地址），curl 有 --noproxy，Python 得自己关。
"""
from __future__ import annotations

import json
import sys
import urllib.error
import urllib.request

BASE = "http://127.0.0.1:3088/api/v1"
OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))


def call(method: str, path: str, body=None, token: str | None = None):
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(BASE + path, data=data, method=method)
    req.add_header("Content-Type", "application/json")
    if token:
        req.add_header("Authorization", f"Bearer {token}")
    try:
        with OPENER.open(req, timeout=15) as resp:
            return resp.status, json.loads(resp.read() or b"null")
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read() or b"null")


def main() -> int:
    status, payload = call("POST", "/auth/login", {"username": "admin", "password": "admin123"})
    if status != 200:
        print(f"登录失败 {status}: {payload}")
        return 1
    tok = payload["access_token"]

    status, proj = call(
        "POST", "/projects", {"name": "【自检】删除级联_临时", "description": "自检后即删"}, tok
    )
    if status != 200:
        print(f"建项目失败 {status}: {proj}")
        return 1
    pid = proj["id"]
    print(f"临时项目 id={pid} 名称={proj['name']}")

    call("POST", f"/projects/{pid}/environments", {"name": "测试环境", "base_url": "http://127.0.0.1"}, tok)
    call("POST", "/design/modules", {"project_id": pid, "name": "自检模块"}, tok)
    call("POST", "/design/apis",
         {"project_id": pid, "name": "自检接口", "method": "GET", "path": "/ping"}, tok)
    for name in ("自检用例甲", "自检用例乙"):
        call("POST", "/design/cases",
             {"project_id": pid, "name": name, "case_type": "api", "method": "GET", "url": "/ping"}, tok)

    status, impact = call("GET", f"/projects/{pid}/delete-impact", token=tok)
    print(f"\n预览 {status}: total={impact['data']['total']}")
    for it in impact["data"]["items"]:
        print(f"    {it['label']}: {it['count']}")

    status, res = call("DELETE", f"/projects/{pid}", token=tok)
    print(f"\n删除 {status}: {res['message']}")

    ok = res["data"]["items"] == impact["data"]["items"]
    print(f"预览清单 == 实删清单: {ok}")

    status, _ = call("GET", f"/projects/{pid}/delete-impact", token=tok)
    print(f"删后再查预览: {status}（应为 404）")

    _, projects = call("GET", "/projects", token=tok)
    names = [p["name"] for p in projects]
    print(f"现存项目: {names}")

    passed = ok and status == 404 and proj["name"] not in names
    print("\n自检" + ("通过" if passed else "未通过"))
    return 0 if passed else 1


if __name__ == "__main__":
    sys.exit(main())
