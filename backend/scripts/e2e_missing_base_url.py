"""真机取证：没选环境时"拼不出完整 URL"报的是诊断，不是 httpx 那句英文。

对应 2026-08-22 报障（执行 #1 的报告首屏只有 ``Request URL is missing an 'http://' …``）。

三段，逐段都是"读回来"那条路：
  ① 接口调试端点：相对路径 + 不选环境 → 拿到诊断。这一段顺带当**进程新鲜度探针**：
     跑的是旧代码时这里回的是那句英文（memory: --reload 卡死会连着几小时跑旧代码，
     而 Windows 进程枚举不能当探针，只能拿行为探）。
  ② 真跑一次执行（不选环境）→ notes 里是诊断。**本段一个字节都不出网**：闸门在
     发请求之前就拒了。
  ③ ``GET /execution/records/{id}`` 读回来再断一次：人看失败执行最常见的姿态是事后
     从记录列表点开，而那条路是从表里读的（§5.39 的教训）。

收尾把 ② 造的执行记录删掉——门禁造的东西要按"每一样"清，否则一轮一条攒在用户的
「执行记录」页上（走平台的 DELETE 端点，它还会 purge_html_report）。

用法：F:/Prism/venv/Scripts/python.exe -X utf8 scripts/e2e_missing_base_url.py
"""
from __future__ import annotations

import json
import sys
import urllib.error
import urllib.request

sys.stdout.reconfigure(encoding="utf-8", errors="replace")  # Windows 控制台是 cp936

API = "http://127.0.0.1:3088/api/v1"
HTTPX_RAW = "missing an 'http://'"
# 本机回环也会被系统代理代走（回的 502 里写的却是目标地址），必须显式清空代理
_opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))

fail: list[str] = []


def ok(label: str, cond: bool, detail: str = "") -> None:
    print(("  [OK]   " if cond else "  [FAIL] ") + label + (f"  -> {detail}" if detail else ""))
    if not cond:
        fail.append(label)


def call(method: str, path: str, body=None, tok: str | None = None):
    data = json.dumps(body, ensure_ascii=False).encode() if body is not None else None
    headers = {"Content-Type": "application/json"}
    if tok:
        headers["Authorization"] = f"Bearer {tok}"
    req = urllib.request.Request(API + path, data=data, method=method, headers=headers)
    try:
        with _opener.open(req, timeout=120) as resp:
            raw = resp.read()
            return resp.status, (json.loads(raw) if raw else None)
    except urllib.error.HTTPError as exc:
        raw = exc.read() or b""
        try:
            return exc.code, json.loads(raw)
        except Exception:  # noqa: BLE001
            return exc.code, raw.decode("utf-8", "replace")


def main() -> int:
    status, body = call("POST", "/auth/login", {"username": "admin", "password": "admin123"})
    if status != 200:
        print(f"登录失败 {status}: {body}（后端 3088 起了吗）")
        return 1
    tok = body["access_token"]

    # ---------- ① 调试端点（兼进程新鲜度探针） ----------
    print("\n== ① 接口调试：相对路径 + 不选环境 ==")
    status, body = call(
        "POST",
        "/design/apis/debug",
        {"method": "GET", "path": "/api/web/sys/admin/authorization/login", "env_id": None},
        tok,
    )
    err = (body or {}).get("error") or ""
    print(f"  HTTP {status}  ok={(body or {}).get('ok')}\n  error: {err}")
    ok("调试端点拒发并给出诊断", (body or {}).get("ok") is False and "没有选择环境" in err, err[:120])
    ok(
        "httpx 那句英文没再出现（同时说明跑的是新代码，不是 --reload 卡住的旧进程）",
        HTTPX_RAW not in err,
        err[:120],
    )
    ok("请求回声照样回（界面「请求地址」栏不空）", bool((body or {}).get("request", {}).get("url")))

    # ---------- ② 真跑一次（不选环境） ----------
    print("\n== ② 执行：不选环境，会话级夹具在最前面 ==")
    status, projects = call("GET", "/projects", tok=tok)
    plist = projects if isinstance(projects, list) else (projects or {}).get("items") or []
    if not plist:
        print("库里没有项目，② 跳过")
        return 1 if fail else 0
    pid = plist[0]["id"]
    status, cases = call("GET", f"/design/cases?project_id={pid}&page_size=1", tok=tok)
    clist = cases if isinstance(cases, list) else (cases or {}).get("items") or []
    if not clist:
        print("该项目下没有用例，② 跳过")
        return 1 if fail else 0

    rec_id = None
    status, run = call(
        "POST",
        "/execution/run",
        {"project_id": pid, "case_ids": [clist[0]["id"]], "name": "取证 未选环境的报文"},
        tok,
    )
    data = (run or {}).get("data") or run or {}
    rec_id = data.get("record_id")
    notes = data.get("notes") or []
    results = data.get("results") or []
    print(f"  执行 #{rec_id}  状态={data.get('status')}")
    for n in notes:
        print(f"  note: {n}")
    joined = " ".join(str(n) for n in notes) + " " + " ".join(str(r.get("error") or "") for r in results)
    ok("报文里点名了「没有选择环境」", "没有选择环境" in joined, joined[:200])
    ok("报文里点名了是哪个地址", "/api/web" in joined or "相对路径" in joined, joined[:200])
    ok("httpx 那句英文彻底不见了", HTTPX_RAW not in joined, joined[:200])
    ok("可行动的指引在报文里（去哪儿选环境）", "新建执行" in joined, joined[:200])

    # ---------- ③ 读回来再断一次 ----------
    if rec_id:
        print("\n== ③ 事后从记录里读回来 ==")
        status, rec = call("GET", f"/execution/records/{rec_id}", tok=tok)
        d = (rec or {}).get("data") or rec or {}
        back = " ".join(str(n) for n in (d.get("notes") or [])) + " " + " ".join(
            str(r.get("error") or "") for r in (d.get("results") or [])
        )
        ok("落库的 notes/error 里也是诊断（不是只在即时响应里）", "没有选择环境" in back, back[:200])
        ok("落库的报文里没有那句英文", HTTPX_RAW not in back, back[:200])

    # ---------- 收尾：把造的记录删掉 ----------
    if rec_id:
        status, _ = call("DELETE", f"/execution/records/{rec_id}", tok=tok)
        print(f"\n清理执行记录 #{rec_id}: HTTP {status}")
        ok("取证自己造的执行记录删干净了", status == 200, f"HTTP {status}")

    print("\n" + "=" * 60)
    print(f"{len(fail)} 项失败：\n  - " + "\n  - ".join(fail) if fail else "全部通过")
    return 1 if fail else 0


if __name__ == "__main__":
    raise SystemExit(main())
