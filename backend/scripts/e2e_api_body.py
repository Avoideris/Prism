"""接口资产 Body 页签四种类型的真机自检：存的是什么 → 线上真的发出去了什么。

历史偏移：`exec_engine.build_plan` 里是 `"body": _jload(a.body, None)`——没走解析口径。
Body 选「表单」或「raw」时，库里存的是 `{"_t":"form"/"raw", …}` 这种**平台内部包装对象**，
于是被当 JSON 体原样发给被测接口。它不会回"你没解析"，只会回一个语义无关的 400/422，
真因（选了表单/raw）从此不出现在任何一条报文里。选「JSON」的不受影响——存的就是裸文本，
所以这个偏移在 JSON 上永远撞不出来，而 JSON 恰好是最常用的那个。

只有真机能验的事：
1. 四种类型各自用对了 httpx 的关键字（data= / content= / json= / 不带体）；
2. 表单值真的 urlencode 了、`${var}` 在表单值里照样渲染；
3. raw 里躲着一段合法 JSON 时**照原样发**（猜成 json= 就等于把用户的选择静默改掉），
   且用户自己声明的 Content-Type 不被覆盖；
4. **任何一条请求体里都不许出现 `_t`** —— 这条就是本次偏移的回归哨兵；
5. 调试端点与执行引擎发出的字节**完全一致**（两边都走 app.core.body 那一份解析）；
6. 报告里标出了这个体是怎么发的（表单体渲染出来也是个 dict，光看内容分不出走的哪条路）。

被测目标是本脚本自己起的回声服务（127.0.0.1:3099）：只有它能告诉我们"线上到底收到了
什么字节"，打后端自己的 /health 是问不出来的。不依赖任何外部服务。

走 urllib + 空 ProxyHandler：本机系统代理会把 127.0.0.1 也代走（回的 502 里写的却是
目标地址），curl 有 --noproxy，Python 得自己关。

用法（后端在 3088）：python scripts/e2e_api_body.py
"""
from __future__ import annotations

import json
import sys
import threading
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

BASE = "http://127.0.0.1:3088"
API = f"{BASE}/api/v1"
ECHO_PORT = 3099
ECHO = f"http://127.0.0.1:{ECHO_PORT}"
OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))

# 前端 serializeBody 存进库的形态（frontend/src/components/api-editor/model.ts）
FORM_BODY = json.dumps(
    {
        "_t": "form",
        "content": "",
        "form": [
            {"key": "user", "value": "admin", "comment": "普通值"},
            {"key": "pwd", "value": "p@ss 1", "comment": "要 urlencode 的"},
            {"key": "pid", "value": "${uid}", "comment": "表单值里的变量"},
        ],
    },
    ensure_ascii=False,
)
# raw 的内容刻意长得像 JSON：猜法与用户的选择相反
RAW_TEXT = '{"looks":"like json"}'
RAW_BODY = json.dumps({"_t": "raw", "content": RAW_TEXT}, ensure_ascii=False)
JSON_BODY = '{"a":"${uid}"}'  # JSON 页签存的是裸文本

RECORDED: list[dict] = []


class Echo(BaseHTTPRequestHandler):
    """回声服务：只记录收到的字节与 Content-Type，恒回 200。"""

    def _handle(self):
        n = int(self.headers.get("Content-Length") or 0)
        raw = self.rfile.read(n) if n else b""
        RECORDED.append(
            {
                "method": self.command,
                "path": self.path,
                "content_type": self.headers.get("Content-Type"),
                "body": raw,
            }
        )
        payload = b'{"ok":true,"status":"ok"}'
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)

    do_GET = do_POST = do_PUT = _handle

    def log_message(self, *args):  # 别把每条请求刷到 stderr
        return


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


def by_path(recs: list[dict]) -> dict[str, dict]:
    return {r["path"]: r for r in recs}


def main() -> int:
    srv = ThreadingHTTPServer(("127.0.0.1", ECHO_PORT), Echo)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    print(f"回声服务已起: {ECHO}")

    status, payload = call("POST", "/auth/login", {"username": "admin", "password": "admin123"})
    if status != 200:
        print(f"登录失败 {status}: {payload}")
        return 1
    tok = payload["access_token"]

    checks: list[tuple[str, bool, str]] = []

    status, proj = call(
        "POST", "/projects", {"name": "【自检】请求体类型_临时", "description": "自检后即删"}, tok
    )
    if status != 200:
        print(f"建项目失败 {status}: {proj}")
        return 1
    pid = proj["id"]
    print(f"临时项目 id={pid}")

    try:
        _s, env = call(
            "POST", f"/projects/{pid}/environments", {"name": "自检回声", "base_url": ECHO}, tok
        )
        call("POST", "/config/variables",
             {"project_id": pid, "name": "uid", "value": "42", "scope": "global"}, tok)

        ok200 = json.dumps([{"type": "status_code", "expected": 200}])
        apis = {}
        for tag, spec in {
            "form": {"name": "表单体", "path": "/echo/form", "body": FORM_BODY},
            "raw": {
                "name": "raw 体（内容像 JSON）",
                "path": "/echo/raw",
                "body": RAW_BODY,
                # 用户自己声明的 Content-Type 不许被 httpx 的 urlencoded 默认值顶掉
                "headers": json.dumps([{"key": "Content-Type", "value": "text/plain"}]),
            },
            "json": {"name": "JSON 体", "path": "/echo/json", "body": JSON_BODY},
            "none": {"name": "无体", "path": "/echo/none", "body": None},
        }.items():
            _s, a = call("POST", "/design/apis", {
                "project_id": pid, "method": "POST", "assertions": ok200, **spec,
            }, tok)
            apis[tag] = a
        print("接口 id=" + " / ".join(f"{k}:{v['id']}" for k, v in apis.items()))

        _s, case = call("POST", "/design/cases", {
            "project_id": pid, "name": "自检：四种请求体", "case_type": "api",
            "api_steps": json.dumps([
                {"title": t, "api_id": apis[t]["id"]} for t in ("form", "raw", "json", "none")
            ]),
        }, tok)
        cid = case["id"]
        print(f"用例 id={cid}")

        # ================= 执行：看回声服务收到了什么字节 =================
        status, out = call("POST", "/execution/run", {
            "name": "自检 请求体类型", "case_ids": [cid], "env_id": env["id"],
        }, tok)
        data = (out or {}).get("data") or {}
        res = (data.get("results") or [{}])[0]
        steps = res.get("steps") or []
        exec_recs = list(RECORDED)
        RECORDED.clear()
        got = by_path(exec_recs)

        print(f"\n执行 {status}: 用例={res.get('status')} 步骤数={len(steps)}")
        for rec in exec_recs:
            print(f"    {rec['method']} {rec['path']:12} "
                  f"[{rec['content_type']}] {rec['body']!r}")
        for st in steps:
            if st.get("error"):
                print(f"    !! {st.get('name')}: {st['error']}")

        form = got.get("/echo/form", {})
        raw = got.get("/echo/raw", {})
        jsn = got.get("/echo/json", {})
        none = got.get("/echo/none", {})
        bodies = b" | ".join(r["body"] for r in exec_recs)

        checks += [
            ("四步都跑了且用例通过", res.get("status") == "passed" and len(steps) == 4,
             f"{res.get('status')} / {len(steps)} 步"),
            ("四条请求都到了回声服务", len(exec_recs) == 4, f"{len(exec_recs)} 条"),
            # 这条就是本次偏移的哨兵：`{"_t":"form",…}` 被当 JSON 体发出去过
            ('没有任何一条请求体里带 "_t"（平台内部结构不许上线）',
             b"_t" not in bodies, bodies.decode("utf-8", "replace")),
            ("表单体走 x-www-form-urlencoded",
             (form.get("content_type") or "") == "application/x-www-form-urlencoded",
             str(form.get("content_type"))),
            ("表单值真的 urlencode 了，且 ${uid} 渲染成 42",
             form.get("body") == b"user=admin&pwd=p%40ss+1&pid=42",
             repr(form.get("body"))),
            ("raw 体按原文字节发（没被猜成 JSON 再编码一遍）",
             raw.get("body") == RAW_TEXT.encode(), repr(raw.get("body"))),
            ("raw 体用户声明的 Content-Type 没被顶掉",
             (raw.get("content_type") or "").startswith("text/plain"),
             str(raw.get("content_type"))),
            ("JSON 体走 application/json",
             "application/json" in (jsn.get("content_type") or ""), str(jsn.get("content_type"))),
            ("JSON 体里的 ${uid} 渲染成 42",
             json.loads(jsn.get("body") or b"{}") == {"a": "42"}, repr(jsn.get("body"))),
            ("Body 选「无」时不带体", none.get("body") == b"", repr(none.get("body"))),
        ]

        # 报告里标出了发送方式：表单体渲染出来也是 dict，光看内容分不出走的哪条路
        report = data.get("report_html")
        html = fetch_text(BASE + report) if report else "<没有 report_html>"
        label = "请求体（表单）"
        esc = "".join(f"\\u{ord(c):04x}" if ord(c) > 127 else c for c in label)
        print(f"\n报告 {report} 长度={len(html)}")
        checks.append((
            "报告里标出了「请求体（表单）」", label in html or esc in html,
            f"两种形态都没找到（{report}）",
        ))

        # ================= 调试端点与执行必须发出同样的字节 =================
        status, dbg = call("POST", "/design/apis/debug", {
            "project_id": pid, "env_id": env["id"],
            "method": "POST", "path": "/echo/form-debug", "body": FORM_BODY,
        }, tok)
        dbg_rec = by_path(list(RECORDED)).get("/echo/form-debug", {})
        echo_kind = ((dbg or {}).get("request") or {}).get("body_kind")
        print(f"\n调试 {status}: ok={dbg.get('ok')} body_kind={echo_kind!r} "
              f"线上字节={dbg_rec.get('body')!r}")
        checks += [
            ("调试端点回声里标了 body_kind=data", echo_kind == "data", str(echo_kind)),
            # 同一段存储文本，两条路发出的字节必须一模一样，否则"调试通了"证明不了"执行能通"
            ("调试与执行发出的字节完全一致",
             dbg_rec.get("body") == form.get("body"),
             f"调试={dbg_rec.get('body')!r} 执行={form.get('body')!r}"),
            ("调试也用了 urlencoded",
             (dbg_rec.get("content_type") or "") == "application/x-www-form-urlencoded",
             str(dbg_rec.get("content_type"))),
        ]
    finally:
        status, _ = call("DELETE", f"/projects/{pid}", token=tok)
        print(f"\n临时项目已删除: HTTP {status}")
        srv.shutdown()

    print()
    passed = True
    for name, ok, detail in checks:
        print(("  [OK] " if ok else "  [!!] ") + name + (f" —— {detail}" if detail and not ok else ""))
        passed = passed and ok
    print("\n自检" + ("通过" if passed else "未通过"))
    return 0 if passed else 1


if __name__ == "__main__":
    sys.exit(main())
