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


#: 每页条数。**注意它不等于"全量"**：这里只决定一次请求拉多少，
#: 翻完所有页才是全量（见 `fetch_all_records`）。
PAGE_SIZE = 200


def fetch_all_records(tok: str) -> list[dict]:
    """分页拉全量执行记录。

    ## 这里原先错在哪（2026-09-15 修，§1.12d）

    原先是一句 ``call("GET", "/execution/records?page_size=200")``，配一个"形状兜底"
    的 `unwrap`。两处叠加成一个**静默成功**：

    1. 那时的端点签名是 ``limit: int = 50``，**只认 `limit`**。`page_size` 是未知查询
       参数，FastAPI **不报错、直接忽略** —— 请求 200 条，实拿 50 条。
    2. `unwrap` 遇到不认识的形状 `return []`。形状万一变了，这里不是报错，
       而是"执行记录共 0 条" → "待删 0 条" → "复查：还剩 0 条" → **退出码 0**。

    于是脚本每次都报成功，而第 51 条之后的门禁造数**一条都没删**。

    现在的规矩：**形状不对就抛，页数不齐就不算拉完**。宁可脚本红着退，
    也不要它绿着说"清干净了"。
    """
    items: list[dict] = []
    page = 1
    while True:
        status, body = call(
            "GET", f"/execution/records?page={page}&page_size={PAGE_SIZE}", tok=tok
        )
        if status != 200:
            raise SystemExit(f"拉记录失败 {status}: {body}")
        if not isinstance(body, dict) or not isinstance(body.get("items"), list):
            raise SystemExit(
                f"/execution/records 的响应不再是分页信封，脚本判据已失效，拒绝按空结果继续："
                f"{str(body)[:300]}"
            )
        items.extend(body["items"])
        pages = body.get("pages")
        if not isinstance(pages, int):
            raise SystemExit(f"分页信封缺 pages，无法确认是否拉完：{str(body)[:300]}")
        if page >= pages:
            return items
        page += 1


def main() -> int:
    apply = "--apply" in sys.argv
    status, body = call("POST", "/auth/login", {"username": "admin", "password": "admin123"})
    if status != 200:
        print(f"登录失败 {status}: {body}")
        return 1
    tok = body["access_token"]

    items = fetch_all_records(tok)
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

    left = [i for i in fetch_all_records(tok) if is_gate(i.get("name") or "")]
    print(f"复查：库里还剩 {len(left)} 条门禁造数" + ("" if not left else f"  {[i['id'] for i in left]}"))
    return 0 if not left else 1


if __name__ == "__main__":
    raise SystemExit(main())
