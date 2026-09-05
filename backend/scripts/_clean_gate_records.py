"""一次性清理：把门禁脚本留在库里的执行记录删掉（走平台自己的 DELETE 端点）。

为什么不用 SQL：`DELETE /execution/records/{id}` 还会 `purge_html_report(id)`，
直接删表会把 reports_output 下的 HTML 留成孤儿，而 SQLite 的 id 会复用、孤儿报告
会串到以后的新记录上（见 execution.py 那句注释）。

判据是名字里带「门禁 / 自检 / E2E / bell-gate」——这几个前缀只有取证脚本会用。
不匹配的一律不动，并在输出里列出来，好让人核对没误伤。

用法：F:/Prism/venv/Scripts/python.exe scripts/_clean_gate_records.py [--apply]
不带 --apply 只列不删。
"""
from __future__ import annotations

import json
import sys
import urllib.error
import urllib.request

API = "http://127.0.0.1:3088/api/v1"
GATE_MARKS = ("门禁", "自检", "E2E", "bell-gate")

# 本机回环也会被系统代理代走（回的 502 里写的却是目标地址），必须显式清空代理
_opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))


def call(method: str, path: str, body=None, tok: str | None = None):
    data = json.dumps(body).encode() if body is not None else None
    headers = {"Content-Type": "application/json"}
    if tok:
        headers["Authorization"] = f"Bearer {tok}"
    req = urllib.request.Request(API + path, data=data, method=method, headers=headers)
    try:
        with _opener.open(req, timeout=30) as resp:
            raw = resp.read()
            return resp.status, (json.loads(raw) if raw else None)
    except urllib.error.HTTPError as exc:
        return exc.code, (exc.read() or b"").decode("utf-8", "replace")


def unwrap(body):
    """`/execution/records` 回裸数组，别的端点套 {code,message,data}；两种都兜。"""
    if isinstance(body, list):
        return body
    if isinstance(body, dict):
        data = body.get("data")
        if isinstance(data, list):
            return data
        if isinstance(data, dict) and isinstance(data.get("items"), list):
            return data["items"]
        if isinstance(body.get("items"), list):
            return body["items"]
    return []


def main() -> int:
    apply = "--apply" in sys.argv
    status, body = call("POST", "/auth/login", {"username": "admin", "password": "admin123"})
    if status != 200:
        print(f"登录失败 {status}: {body}")
        return 1
    tok = body["access_token"]

    status, body = call("GET", "/execution/records?page_size=200", tok=tok)
    if status != 200:
        print(f"拉记录失败 {status}: {body}")
        return 1
    items = unwrap(body)
    print(f"执行记录共 {len(items)} 条")

    def is_gate(name: str) -> bool:
        return any(m in (name or "") for m in GATE_MARKS)

    keep = [(i["id"], i.get("name")) for i in items if not is_gate(i.get("name") or "")]
    drop = [(i["id"], i.get("name")) for i in items if is_gate(i.get("name") or "")]
    print(f"判为用户数据、保留 {len(keep)} 条：")
    for rid, name in keep:
        print(f"    #{rid} {name}")
    print(f"判为门禁造数、待删 {len(drop)} 条：")
    for rid, name in drop:
        print(f"    #{rid} {name}")

    if not apply:
        print("\n（只列不删。加 --apply 才真删）")
        return 0

    gone = 0
    for rid, name in drop:
        status, _ = call("DELETE", f"/execution/records/{rid}", tok=tok)
        gone += status == 200
        print(f"  删 #{rid} {name} -> HTTP {status}")
    print(f"\n已删 {gone}/{len(drop)} 条")

    status, body = call("GET", "/execution/records?page_size=200", tok=tok)
    left = [i for i in unwrap(body) if is_gate(i.get("name") or "")]
    print(f"复查：库里还剩 {len(left)} 条门禁造数" + ("" if not left else f"  {[i['id'] for i in left]}"))
    return 0 if not left else 1


if __name__ == "__main__":
    raise SystemExit(main())
