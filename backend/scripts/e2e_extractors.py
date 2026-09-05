"""§5.35 变量提取的真机自检：接口资产上配提取器 → 两步用例真执行 → 核对逐条明细。

验的是五件只有真机能验的事：

1. 提取器**存在接口资产上**并被执行器读到（`apis.extractors` → build_plan → 步骤执行）。
2. 七种来源里能在本机验的五种（body/raw/regex/header/status/elapsed）各自真取到了值，
   **未命中的那一条也在明细里**（`ok=false` + 说明），而不是静默消失。
   cookie 来源本机没有会下发 Set-Cookie 的免鉴权端点，靠单测覆盖
   （tests/test_extractors.py::test_source_cookie_is_case_sensitive_and_not_collapsed）。
3. 提取到的变量**真的进了后续步骤的请求**：第 2 步地址里的 `${hstatus}` 变成了 `ok`。
4. 提取一旦取不到，后续步骤按 §5.33 **拒发**并点名是哪个占位符——这条最要紧：
   报错必须停在"提取没匹配上"，而不是让被测系统收到一个字面量再回个语义无关的 4xx。
5. 明细一路写进了**真报告文件**（不是只在内存里）：抓 report.html 找「变量提取」。

只碰自己造的临时项目，跑完连项目一起删（级联清掉接口与用例）。
打的目标是后端自己的 /health，不依赖任何外部服务。

走 urllib + 空 ProxyHandler：本机系统代理会把 127.0.0.1 也代走（回的 502 里写的却是
目标地址），curl 有 --noproxy，Python 得自己关。

用法（后端在 3088）：python scripts/e2e_extractors.py
"""
from __future__ import annotations

import json
import sys
import urllib.error
import urllib.request

BASE = "http://127.0.0.1:3088"
API = f"{BASE}/api/v1"
OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))

# 第 1 步的接口资产上挂的提取器：五种来源 + 一条**故意取不到**的
EXTRACTORS = [
    {"name": "hstatus", "source": "body", "expr": "$.status", "scope": "global"},
    {"name": "raw_txt", "source": "raw", "expr": "", "scope": "temp"},
    {"name": "re_ok", "source": "regex", "expr": r'"status"\s*:\s*"(\w+)"', "scope": "global"},
    {"name": "ctype", "source": "header", "expr": "CONTENT-TYPE", "scope": "temp"},
    {"name": "sc", "source": "status", "expr": "", "scope": "temp"},
    {"name": "cost", "source": "elapsed", "expr": "", "scope": "temp"},
    # 取不到的那条：变量不会被创建，但明细里必须留一行说清"没匹配上"
    {"name": "nope", "source": "body", "expr": "$.data.没这个字段", "scope": "temp"},
]


def call(method: str, path: str, body=None, token: str | None = None):
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(API + path, data=data, method=method)
    req.add_header("Content-Type", "application/json")
    if token:
        req.add_header("Authorization", f"Bearer {token}")
    try:
        with OPENER.open(req, timeout=180) as resp:
            return resp.status, json.loads(resp.read() or b"null")
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read() or b"null")


def fetch_text(url: str) -> str:
    try:
        with OPENER.open(url, timeout=30) as resp:
            return resp.read().decode("utf-8", "replace")
    except Exception as exc:  # noqa: BLE001
        return f"<抓不到: {exc}>"


def rows_of(step: dict) -> dict[str, dict]:
    """一个步骤的提取明细，按变量名索引。"""
    return {r["name"]: r for r in step.get("extractions") or []}


def main() -> int:
    status, payload = call("POST", "/auth/login", {"username": "admin", "password": "admin123"})
    if status != 200:
        print(f"登录失败 {status}: {payload}")
        return 1
    tok = payload["access_token"]

    checks: list[tuple[str, bool, str]] = []

    status, proj = call(
        "POST", "/projects", {"name": "【自检】变量提取_临时", "description": "自检后即删"}, tok
    )
    if status != 200:
        print(f"建项目失败 {status}: {proj}")
        return 1
    pid = proj["id"]
    print(f"临时项目 id={pid}")

    try:
        # ---- 环境：base_url 指向后端自己 ----
        _s, env = call("POST", f"/projects/{pid}/environments",
                       {"name": "自检本机", "base_url": BASE}, tok)

        # ---- 接口 1：带提取器；接口 2：引用第 1 步提出来的变量 ----
        _s, a1 = call("POST", "/design/apis", {
            "project_id": pid, "name": "健康检查（提取）", "method": "GET", "path": "/health",
            "assertions": json.dumps([{"type": "status_code", "expected": 200}]),
            "extractors": json.dumps(EXTRACTORS),
        }, tok)
        _s, a2 = call("POST", "/design/apis", {
            "project_id": pid, "name": "回引提取的变量", "method": "GET",
            # 地址与请求头两处都引用：一处生效不代表另一处也接上了
            "path": "/health?from=${hstatus}&re=${re_ok}",
            "headers": json.dumps([{"key": "X-From", "value": "${hstatus}"}]),
            "assertions": json.dumps([{"type": "status_code", "expected": 200}]),
        }, tok)
        print(f"接口 id={a1['id']} / {a2['id']}")

        _s, case = call("POST", "/design/cases", {
            "project_id": pid, "name": "自检：提取变量并回引", "case_type": "api",
            "api_steps": json.dumps([
                {"title": "取值", "api_id": a1["id"]},
                {"title": "回引", "api_id": a2["id"]},
            ]),
        }, tok)
        cid = case["id"]
        print(f"用例 id={cid}")

        # ================= 第一轮：全部按预期取到 =================
        status, out = call("POST", "/execution/run", {
            "name": "自检 提取变量", "case_ids": [cid], "env_id": env["id"],
        }, tok)
        data = (out or {}).get("data") or {}
        res = (data.get("results") or [{}])[0]
        steps = res.get("steps") or []
        s1 = steps[0] if steps else {}
        s2 = steps[1] if len(steps) > 1 else {}
        r1 = rows_of(s1)

        print(f"\n第一轮 {status}: 用例={res.get('status')} 步骤数={len(steps)}")
        for row in s1.get("extractions") or []:
            mark = "OK" if row.get("ok") else "!!"
            shown = row.get("value") if row.get("ok") else row.get("error")
            print(f"    [{mark}] {row.get('name'):8} {row.get('source'):8} "
                  f"{row.get('expr') or '-':28} → {shown}")
        print(f"    第 2 步地址: {(s2.get('request') or {}).get('url')}")
        print(f"    第 2 步 X-From: {((s2.get('request') or {}).get('headers') or {}).get('X-From')}")
        print(f"    用例级 extracted: {json.dumps(res.get('extracted'), ensure_ascii=False)}")

        url2 = (s2.get("request") or {}).get("url") or ""
        hdr2 = ((s2.get("request") or {}).get("headers") or {}).get("X-From")
        extracted = res.get("extracted") or {}
        checks += [
            ("两步都跑了且用例通过", res.get("status") == "passed" and len(steps) == 2,
             f"{res.get('status')} / {len(steps)} 步 / {s1.get('error') or s2.get('error') or ''}"),
            ("接口资产上的提取器被执行器读到了（明细非空）", len(r1) == len(EXTRACTORS),
             f"{len(r1)} 行，期望 {len(EXTRACTORS)}"),
            ("body JSONPath 取到 $.status", r1.get("hstatus", {}).get("value") == "ok",
             str(r1.get("hstatus"))),
            ("raw 取到整段响应原文",
             '"status"' in str(r1.get("raw_txt", {}).get("value") or ""), str(r1.get("raw_txt"))),
            ("regex 取的是第 1 个捕获组", r1.get("re_ok", {}).get("value") == "ok",
             str(r1.get("re_ok"))),
            # 头名大小写不敏感：这里刻意全大写写 CONTENT-TYPE
            ("header 大小写不敏感",
             "json" in str(r1.get("ctype", {}).get("value") or "").lower(), str(r1.get("ctype"))),
            ("status 取到状态码", r1.get("sc", {}).get("value") == 200, str(r1.get("sc"))),
            ("elapsed 取到耗时（数字）",
             isinstance(r1.get("cost", {}).get("value"), int), str(r1.get("cost"))),
            # 未命中的那一行必须在，且说的是"取不到"而不是"格式不对"
            ("未命中也留一行明细，且写明取不到",
             r1.get("nope", {}).get("ok") is False and "取不到" in (r1.get("nope", {}).get("error") or ""),
             str(r1.get("nope"))),
            ("未命中的变量不进 extracted", "nope" not in extracted, str(list(extracted))),
            # 变量真的流到了下一步——这才是"提取有用"的证据
            ("第 2 步地址里的 ${hstatus} 换成了 ok", "from=ok" in url2, url2),
            ("第 2 步地址里的 ${re_ok} 也换上了", "re=ok" in url2, url2),
            ("第 2 步请求头里的 ${hstatus} 换成了 ok", hdr2 == "ok", str(hdr2)),
            ("第 2 步没有残留字面量", "${" not in url2 and "${" not in str(hdr2), url2),
        ]

        # 报告文件里要能找到明细。report.html 里中文可能是 \uXXXX 转义（data-jsonblob
        # 用 ensure_ascii 是正常的），所以两种形态都认一下。
        report = data.get("report_html")
        html = fetch_text(BASE + report) if report else "<没有 report_html>"
        esc = "".join(f"\\u{ord(c):04x}" for c in "变量提取")
        print(f"\n报告 {report} 长度={len(html)}")
        checks.append((
            "报告文件里能找到「变量提取」明细",
            "变量提取" in html or esc in html,
            f"两种形态都没找到（{report}）",
        ))

        # ================= 第二轮：把表达式改错 → 后续步骤必须拒发 =================
        broken = [dict(x) for x in EXTRACTORS]
        broken[0] = {**broken[0], "expr": "$.statuss"}  # 多打一个 s
        call("PUT", f"/design/apis/{a1['id']}", {"extractors": json.dumps(broken)}, tok)

        status, out2 = call("POST", "/execution/run", {
            "name": "自检 提取变量（改错）", "case_ids": [cid], "env_id": env["id"],
        }, tok)
        data2 = (out2 or {}).get("data") or {}
        res2 = (data2.get("results") or [{}])[0]
        steps2 = res2.get("steps") or []
        b1 = rows_of(steps2[0] if steps2 else {})
        bad_step = steps2[1] if len(steps2) > 1 else {}
        err = bad_step.get("error") or ""
        print(f"\n第二轮（表达式写错）{status}: 用例={res2.get('status')}")
        print(f"    hstatus 明细: {b1.get('hstatus')}")
        print(f"    第 2 步: 状态={bad_step.get('status')} 响应={bad_step.get('response')}")
        print(f"    第 2 步报文: {err}")

        checks += [
            ("改错后 hstatus 记为未命中",
             b1.get("hstatus", {}).get("ok") is False, str(b1.get("hstatus"))),
            # 其余几条不许被连累：一条配错不该让整组提取罢工
            ("同组其它提取器照常命中",
             all(b1.get(n, {}).get("ok") for n in ("re_ok", "sc", "cost")),
             str({n: b1.get(n, {}).get("ok") for n in ("re_ok", "sc", "cost")})),
            ("取不到 → 后续步骤拒发（不是照着字面量发出去）",
             bad_step.get("status") == "error" and not bad_step.get("response"),
             f"status={bad_step.get('status')} response={bad_step.get('response')}"),
            ("报文点名是哪个占位符", "${hstatus}" in err, err),
            ("报文说清了没发请求", "未发送请求" in err, err),
            ("用例不判通过", res2.get("status") != "passed", str(res2.get("status"))),
        ]
    finally:
        status, _ = call("DELETE", f"/projects/{pid}", token=tok)
        print(f"\n临时项目已删除: HTTP {status}")

    print()
    passed = True
    for name, ok, detail in checks:
        print(("  [OK] " if ok else "  [!!] ") + name + (f" —— {detail}" if detail and not ok else ""))
        passed = passed and ok
    print("\n自检" + ("通过" if passed else "未通过"))
    return 0 if passed else 1


if __name__ == "__main__":
    sys.exit(main())
