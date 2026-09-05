"""真机取证：会话级夹具在**两种报告**里都看得见（§5.43 报障）。

报障那天：夹具 #1「登录获取token」`scope=session`、执行通过，而报告产物里
「夹具」「登录获取token」「会话级」一个字都没有——会话档的记录只进了 `plan.notes`，
报告页压根不吃 notes。

两段，对应两条**真实存在**的报告路径（少验一条就等于"报告里有没有夹具"取决于并发线程数）：
  ① workers=1 → 真 pytest-xhtml 产物 → 面板是**事后补**的（会话档 teardown 跑在 pytest
     写完报告之后，插件拿不到）。这一段顺带当**进程新鲜度探针**：跑旧代码时产物里没有面板。
  ② workers=2 → 平台自绘兜底页 → 面板在渲染时就拼进去。

两段都按"读回来"那条路取证：拿 `GET /html-reports/record-{id}/report.html`，
也就是用户点「查看报告」真正打开的那个文件，不看内存里的字符串。

**注意**：pytest-xhtml 报告里插件自己写的中文是 `\\uXXXX` 转义的（用例名要按转义形态找），
而平台事后补进去的这段面板是原文——所以两种形态都断一次，别把"没找到"当成"没渲染"。

收尾把两条执行记录都删掉（走平台的 DELETE 端点，它会一并 purge 报告目录）。
**不动用户自己的记录**：只删本脚本创建的那两个 id。

用法：F:/Prism/venv/Scripts/python.exe -X utf8 scripts/e2e_report_session_fixture.py
"""
from __future__ import annotations

import json
import sys
import urllib.error
import urllib.request

sys.stdout.reconfigure(encoding="utf-8", errors="replace")  # Windows 控制台是 cp936

BASE = "http://127.0.0.1:3088"
API = f"{BASE}/api/v1"
# 本机回环也会被系统代理代走（回的 502 里写的却是目标地址），必须显式清空代理
_opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))

MARKER = 'data-atpd="session-fixtures"'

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
        with _opener.open(req, timeout=300) as resp:
            raw = resp.read()
            return resp.status, (json.loads(raw) if raw else None)
    except urllib.error.HTTPError as exc:
        raw = exc.read() or b""
        try:
            return exc.code, json.loads(raw)
        except Exception:  # noqa: BLE001
            return exc.code, raw.decode("utf-8", "replace")


def fetch_report(url: str) -> str:
    """按用户点「查看报告」的那条路取产物（url 形如 /html-reports/record-N/report.html）。"""
    req = urllib.request.Request(BASE + url)
    with _opener.open(req, timeout=60) as resp:
        return resp.read().decode("utf-8", "replace")


def unwrap(body):
    if isinstance(body, list):
        return body
    if isinstance(body, dict):
        for key in ("items", "data"):
            v = body.get(key)
            if isinstance(v, list):
                return v
            if isinstance(v, dict) and isinstance(v.get("items"), list):
                return v["items"]
    return []


def run_once(tok: str, pid: int, case_id: int, env_id: int | None, workers: int, name: str):
    status, run = call(
        "POST",
        "/execution/run",
        {"project_id": pid, "case_ids": [case_id], "env_id": env_id,
         "workers": workers, "name": name},
        tok,
    )
    data = (run or {}).get("data") or run or {}
    return data


def check_report(tag: str, rec_id: int, kind_want: str, fx_name: str, tok: str) -> None:
    status, rec = call("GET", f"/execution/records/{rec_id}", tok=tok)
    d = (rec or {}).get("data") or rec or {}
    url = d.get("report_html")
    kind = d.get("report_html_kind")
    print(f"  报告：kind={kind}  url={url}")
    ok(f"{tag} 报告类型是 {kind_want}", kind == kind_want, str(kind))
    if not url:
        ok(f"{tag} 有报告可看", False, "report_html 为空")
        return
    html = fetch_report(url)
    print(f"  产物大小 {len(html)} 字节")
    ok(f"{tag} 报告里有会话级夹具面板", MARKER in html)
    # 面板是平台自己拼的，中文是原文；插件写的中文才是 \uXXXX 转义
    esc = json.dumps(fx_name)[1:-1]
    ok(f"{tag} 面板里点名了夹具「{fx_name}」", (fx_name in html) or (esc in html))
    ok(f"{tag} 写了作用域「会话级」", "会话级" in html)
    ok(f"{tag} 写了阶段「前置」", "前置" in html)
    ok(f"{tag} 面板只有一份（幂等）", html.count(MARKER) == 1, f"{html.count(MARKER)} 份")


def main() -> int:
    status, body = call("POST", "/auth/login", {"username": "admin", "password": "admin123"})
    if status != 200:
        print(f"登录失败 {status}: {body}（后端 3088 起了吗）")
        return 1
    tok = body["access_token"]

    # ---------- 前置：找一个装了会话档夹具的项目 ----------
    projects = unwrap((call("GET", "/projects", tok=tok))[1])
    target = None
    for p in projects:
        fxs = unwrap((call("GET", f"/design/api-fixtures?project_id={p['id']}", tok=tok))[1])
        sess = [f for f in fxs if f.get("scope") == "session" and f.get("enabled")]
        if not sess:
            continue
        cases = unwrap((call("GET", f"/design/cases?project_id={p['id']}&page_size=1", tok=tok))[1])
        if not cases:
            continue
        envs = unwrap((call("GET", f"/projects/{p['id']}/environments", tok=tok))[1])
        target = (p, sess[0], cases[0], envs[0] if envs else None)
        break
    if not target:
        print("库里没有「装了启用中的会话档夹具、且有用例」的项目，先建一个再跑本门禁。")
        return 1
    proj, fx, case, env = target
    # 环境必须选上：夹具引用的接口是相对路径，不选环境会拼不出完整 URL（§5.41）
    env_id = env["id"] if env else None
    print(f"项目 #{proj['id']} {proj['name']}  夹具「{fx['name']}」（{fx['scope']}）"
          f"  用例 #{case['id']} {case.get('name')}  环境 {env_id}")

    created: list[int] = []
    try:
        # ---------- ① workers=1：真 pytest-xhtml 产物，面板是事后补的 ----------
        print("\n== ① workers=1 → 真 pytest-xhtml 报告 ==")
        d = run_once(tok, proj["id"], case["id"], env_id, 1, "取证 会话夹具进报告 xhtml")
        rec_id = d.get("record_id")
        if rec_id:
            created.append(rec_id)
        print(f"  执行 #{rec_id}  状态={d.get('status')}  engine={d.get('engine')}")
        for n in d.get("notes") or []:
            print(f"  note: {n}")
        check_report("xhtml", rec_id, "xhtml", fx["name"], tok)

        # ---------- ② workers=2：平台自绘兜底页 ----------
        print("\n== ② workers=2 → 平台自绘兜底页 ==")
        d = run_once(tok, proj["id"], case["id"], env_id, 2, "取证 会话夹具进报告 builtin")
        rec_id = d.get("record_id")
        if rec_id:
            created.append(rec_id)
        print(f"  执行 #{rec_id}  状态={d.get('status')}  engine={d.get('engine')}")
        check_report("自绘页", rec_id, "builtin", fx["name"], tok)
    finally:
        # ---------- 收尾：只删本脚本造的那几条 ----------
        print()
        for rid in created:
            status, _ = call("DELETE", f"/execution/records/{rid}", tok=tok)
            print(f"清理执行记录 #{rid}: HTTP {status}")
            ok(f"取证造的执行记录 #{rid} 删干净了", status == 200, f"HTTP {status}")

    print("\n" + "=" * 60)
    print(f"{len(fail)} 项失败：\n  - " + "\n  - ".join(fail) if fail else "全部通过")
    return 1 if fail else 0


if __name__ == "__main__":
    raise SystemExit(main())
