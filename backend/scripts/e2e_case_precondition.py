"""用例级前置脚本（§5.52）的真机取证：UI 用例的前置真的跑了 + 跳过留痕读得回来。

修真前的两条症状，这支脚本各配一条会红的判据：

  1. **UI 用例的用例级前置永远不跑**。前置原先挂在 ``ApiCaseRunner.run()`` 里，UI 用例
     走 ``run_ui_case`` 那条分支压根不进来 —— 用户在「前置条件」Tab 里写
     ``set_var('x', ...)``、保存、执行，脚本被静默丢弃。
     判据不看日志、不看变量表，看**回声服务收到了什么路径**：UI 步骤 goto 的地址里
     嵌着前置设的值，收到 ``/ui-pre/<那个值>`` 就说明前置真的跑在了 UI 之前。
     配反证：同一条用例清空前置再跑，必须收不到（占位符硬拒发 §5.33 会挡住那一步）。
  2. **跳过是静默的**：未知语言 / 未装 quickjs 时 ``return`` 走人，用例照样绿，
     "脚本一行没跑"在界面上没有任何痕迹。修真后写 ``res["pre_skipped"]`` ——
     但只在即时响应里带着不算数（§5.39 的教训），所以这里**读回来那条路**验：
     ``GET /execution/records/{id}`` 拿落库的那份，再抓报告 HTML 看有没有那句话。

第三段顺手钉住没变的语义：用例级前置**失败** → 整例 error（接口级前置失败只让单步
error，是另一条路）。

只碰自己造的项目与自己造的执行记录，跑完按「每一样」清（4 条执行记录先删、再删项目
——反过来会被项目级联抢先，判据就分不出"没删掉"和"已被级联删掉"）。
走 urllib + 空 ProxyHandler：本机系统代理会把 127.0.0.1 也代走（回的 502 里写的
却是目标地址），curl 有 --noproxy，Python 得自己关。

用法（后端已在 3088 跑）：python scripts/e2e_case_precondition.py
"""
from __future__ import annotations

import json
import sys
import threading
import urllib.error
import urllib.request
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

BASE = "http://127.0.0.1:3088/api/v1"
ECHO_PORT = 3097
ECHO_BASE = f"http://127.0.0.1:{ECHO_PORT}"
OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))

# 前置脚本要 set 的值。带随机后缀：路径命中必须来自**这一次**执行，
# 不能是上一次跑门禁留下的回声记录（回声服务每次新起，这里是双保险）。
MARK = f"ui-pre-{uuid.uuid4().hex[:8]}"
hits: list[str] = []


def call(method: str, path: str, body=None, token: str | None = None):
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(BASE + path, data=data, method=method)
    req.add_header("Content-Type", "application/json")
    if token:
        req.add_header("Authorization", f"Bearer {token}")
    try:
        with OPENER.open(req, timeout=300) as resp:
            return resp.status, json.loads(resp.read() or b"null")
    except urllib.error.HTTPError as e:
        raw = e.read()
        try:
            return e.code, json.loads(raw or b"null")
        except ValueError:
            return e.code, {"detail": raw.decode("utf-8", "replace")[:300]}


def fetch_text(url: str) -> str:
    """抓一段纯文本（报告 HTML）。抓不到回空串，由调用方判死活。"""
    try:
        with OPENER.open(urllib.request.Request(url), timeout=60) as resp:
            return resp.read().decode("utf-8", "replace")
    except Exception as exc:  # noqa: BLE001
        return f"<抓取失败: {exc}>"


class EchoHandler(BaseHTTPRequestHandler):
    """记录每一次命中的路径。UI 前置生效的全部证据就在这一列里。"""

    def _handle(self):
        length = int(self.headers.get("Content-Length") or 0)
        if length:
            self.rfile.read(length)
        hits.append(self.path)
        body = json.dumps({"ok": True, "path": self.path}).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    do_GET = do_POST = _handle  # noqa: N815

    def log_message(self, *_args):  # 静音，别把控制台冲掉
        pass


def main() -> int:  # noqa: C901
    srv = ThreadingHTTPServer(("127.0.0.1", ECHO_PORT), EchoHandler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    print(f"回声服务 :{ECHO_PORT}    UI 前置将 set_var('probe', '{MARK}')")

    status, payload = call("POST", "/auth/login", {"username": "admin", "password": "admin123"})
    if status != 200:
        print(f"登录失败 {status}: {payload}")
        return 1
    tok = payload["access_token"]

    checks: list[tuple[str, bool, str]] = []
    records: list[int] = []  # 本脚本造出来的执行记录，最后逐条删
    status, proj = call(
        "POST", "/projects", {"name": "【自检】用例级前置_临时", "description": "自检后即删"}, tok
    )
    if status != 200:
        print(f"建项目失败 {status}: {proj}")
        return 1
    pid = proj["id"]
    print(f"临时项目 id={pid}")

    try:
        _s, env = call("POST", f"/projects/{pid}/environments",
                       {"name": "自检回声", "base_url": ECHO_BASE}, tok)
        env_id = env["id"]

        # ================= 第一段：UI 用例的用例级前置 =================
        # goto 的地址里嵌 ${probe}：前置跑了才拼得出来，没跑就被 §5.33 硬拒发挡住。
        status, ui_case = call("POST", "/design/cases", {
            "project_id": pid, "name": "自检 UI 前置", "case_type": "ui",
            "url": "/start",
            "pre_language": "python",
            "pre_script": f"set_var('probe', '{MARK}')",
            "ui_steps": json.dumps([
                {"title": "打开前置拼出来的地址", "action": "goto",
                 "value": f"{ECHO_BASE}/ui-pre/${{probe}}"}
            ]),
        }, tok)
        if status != 200:
            print(f"建 UI 用例失败 {status}: {ui_case}")
            return 1
        ui_id = ui_case["id"]
        print(f"UI 用例 id={ui_id}  步骤 goto {ECHO_BASE}/ui-pre/$" + "{probe}")

        hits.clear()
        status, out = call("POST", "/execution/run", {
            "name": "自检 UI 用例级前置", "case_ids": [ui_id], "env_id": env_id,
        }, tok)
        data = (out or {}).get("data") or {}
        if data.get("record_id"):
            records.append(data["record_id"])
        ui_res = (data.get("results") or [{}])[0]
        print(f"\n第一段 {status}: 通过={data.get('passed')} 失败={data.get('failed')} "
              f"引擎={data.get('engine')}")
        print(f"    回声服务收到 {len(hits)} 个请求：{hits}")
        for s in ui_res.get("steps") or []:
            print(f"        步骤「{s.get('name')}」{s.get('status')}"
                  + (f" —— {str(s.get('error'))[:160]}" if s.get("error") else ""))

        checks += [
            (f"UI 前置真的跑了：回声服务收到 /ui-pre/{MARK}",
             any(h == f"/ui-pre/{MARK}" for h in hits), f"收到的是 {hits}"),
            ("UI 用例整条通过", ui_res.get("status") == "passed",
             f"status={ui_res.get('status')} error={str(ui_res.get('error'))[:160]}"),
        ]

        # ---- 反证：清空前置，同一条用例必须失败且收不到那条请求 ----
        # 缺这一段的话，"收到了 /ui-pre/xxx" 也可能来自别的什么东西（起始页、重试）。
        call("PUT", f"/design/cases/{ui_id}", {"pre_script": ""}, tok)
        hits.clear()
        status, out_neg = call("POST", "/execution/run", {
            "name": "自检 UI 前置（反证：清空前置）", "case_ids": [ui_id], "env_id": env_id,
        }, tok)
        data_neg = (out_neg or {}).get("data") or {}
        if data_neg.get("record_id"):
            records.append(data_neg["record_id"])
        neg_res = (data_neg.get("results") or [{}])[0]
        neg_step_err = " ".join(str(s.get("error") or "") for s in neg_res.get("steps") or [])
        print(f"\n反证（清空前置）{status}: 通过={data_neg.get('passed')} "
              f"失败={data_neg.get('failed')}")
        print(f"    回声服务收到 {len(hits)} 个请求：{hits}")
        print(f"    步骤错误：{neg_step_err[:200]}")
        checks += [
            ("反证：没有前置时那条请求发不出去", all(f"/ui-pre/{MARK}" != h for h in hits),
             f"收到的是 {hits}"),
            ("反证：没有前置时用例判失败（占位符未命中，不静默发裸 ${} 出去）",
             neg_res.get("status") != "passed", f"status={neg_res.get('status')}"),
            ("反证：错误里点名了没命中的变量名", "probe" in neg_step_err,
             neg_step_err[:200] or "（一个字都没说）"),
        ]

        # ================= 第二段：跳过留痕，走「读回来」那条路 =================
        _s, echo_api = call("POST", "/design/apis", {
            "project_id": pid, "name": "自检回声", "method": "GET", "path": "/echo",
            "assertions": json.dumps([{"type": "status_code", "expected": 200}]),
        }, tok)
        status, skip_case = call("POST", "/design/cases", {
            "project_id": pid, "name": "自检 未知前置语言", "case_type": "api",
            # 前端下拉只给 python/javascript；ts 是从脚本库粘内容时把语言一起粘过来的形态
            "pre_language": "typescript",
            "pre_script": "console.log('这一行永远不会跑')",
            "api_steps": json.dumps([{"title": "回声", "api_id": echo_api["id"]}]),
        }, tok)
        if status != 200:
            print(f"建 API 用例失败 {status}: {skip_case}")
            return 1
        skip_id = skip_case["id"]

        status, out2 = call("POST", "/execution/run", {
            "name": "自检 未知前置语言留痕", "case_ids": [skip_id], "env_id": env_id,
        }, tok)
        data2 = (out2 or {}).get("data") or {}
        rec_id = data2.get("record_id")
        if rec_id:
            records.append(rec_id)
        live_res = (data2.get("results") or [{}])[0]
        print(f"\n第二段 {status}: 通过={data2.get('passed')} 失败={data2.get('failed')} "
              f"record_id={rec_id}")
        print(f"    即时响应 pre_skipped = {live_res.get('pre_skipped')!r}")

        # 关键：从库里读回来（不是复用上面那份即时响应）
        status, back = call("GET", f"/execution/records/{rec_id}", token=tok)
        back_data = (back or {}).get("data") or {}
        back_res = (back_data.get("results") or [{}])[0]
        print(f"    读回来 pre_skipped = {back_res.get('pre_skipped')!r}")
        checks += [
            ("未知语言不改判用例状态（仍 passed）", back_res.get("status") == "passed",
             f"status={back_res.get('status')}"),
            ("跳过留痕落库了、读得回来（不只在即时响应里）",
             "未知前置语言" in str(back_res.get("pre_skipped") or ""),
             f"读回来的是 {back_res.get('pre_skipped')!r}"),
            ("留痕里点明了是哪种语言", "typescript" in str(back_res.get("pre_skipped") or ""),
             str(back_res.get("pre_skipped"))[:200]),
            ("留痕里列出了执行引擎认的语言",
             all(x in str(back_res.get("pre_skipped") or "") for x in ("python", "javascript")),
             str(back_res.get("pre_skipped"))[:200]),
        ]

        # 报告 HTML 里也得看得见（report_detail 那一半）
        report_url = back_data.get("report_html") or ""
        if report_url.startswith("/"):
            report_url = "http://127.0.0.1:3088" + report_url
        html = fetch_text(report_url) if report_url else "<没有报告地址>"
        # 明细片段是塞进 pytest-xhtml 的 `data-jsonblob` 里的，那层 json.dumps 带
        # ensure_ascii，于是中文在**文件原文**里是一串 \\u 转义（一个汉字 6 个 ASCII 字符）
        # —— grep 原文找不到是正常的（同 html-report-two-escaping-layers 那条教训）。
        # 所以两种形态都认，并打出命中的是哪种。
        needle = "前置脚本被跳过"
        escaped = json.dumps(needle)[1:-1]
        where = "原文" if needle in html else ("\\u 转义" if escaped in html else "没找到")
        print(f"    报告 {report_url or '（无）'} 长度 {len(html)}，那句话以「{where}」形态出现")
        checks += [
            ("报告 HTML 里能看见「前置脚本被跳过」", needle in html or escaped in html,
             f"报告长度 {len(html)}，前 120 字：{html[:120]}"),
            ("报告里用的是琥珀提示位、不是失败红（atpd-note）", "atpd-note" in html,
             "没找到 atpd-note"),
        ]

        # ================= 第三段：前置失败 → 整例 error（语义未变）=================
        status, bad_case = call("POST", "/design/cases", {
            "project_id": pid, "name": "自检 前置抛异常", "case_type": "api",
            "pre_language": "python",
            "pre_script": "raise RuntimeError('准备数据失败')",
            "api_steps": json.dumps([{"title": "回声", "api_id": echo_api["id"]}]),
        }, tok)
        bad_id = bad_case["id"]
        hits.clear()
        status, out3 = call("POST", "/execution/run", {
            "name": "自检 前置失败整例 error", "case_ids": [bad_id], "env_id": env_id,
        }, tok)
        data3 = (out3 or {}).get("data") or {}
        if data3.get("record_id"):
            records.append(data3["record_id"])
        bad_res = (data3.get("results") or [{}])[0]
        print(f"\n第三段 {status}: 用例状态={bad_res.get('status')} "
              f"error={str(bad_res.get('error'))[:120]}")
        print(f"    回声服务收到 {len(hits)} 个请求：{hits}")
        checks += [
            ("前置失败 → 整例 error", bad_res.get("status") == "error",
             f"status={bad_res.get('status')}"),
            ("错误里带上了脚本自己抛的那句话",
             "准备数据失败" in str(bad_res.get("error") or ""), str(bad_res.get("error"))[:200]),
            ("前置失败时用例本体一行没跑（回声服务零命中）", not hits, f"收到 {hits}"),
        ]
    finally:
        # 顺序有讲究：**先删执行记录、再删项目**。删项目会级联清掉本项目的执行记录
        # （§5.31，project_purge 里的 execution_records 那一步），反过来写的话这几条
        # DELETE 全回 404 —— 那不是"没删掉"，是"已经被级联删了"，但判据分不出这两种，
        # 于是一个恒红的清理断言。走平台端点删还有个好处：报告目录那些磁盘产物一起清。
        left = []
        for rid in records:
            st, _ = call("DELETE", f"/execution/records/{rid}", token=tok)
            if st != 200:
                left.append(f"#{rid}→HTTP {st}")
        checks.append((f"自造的 {len(records)} 条执行记录已删除", not left, ";".join(left)))
        status, _ = call("DELETE", f"/projects/{pid}", token=tok)
        checks.append(("临时项目已删除", status == 200, f"HTTP {status}"))
        srv.shutdown()

    print()
    passed = True
    for name, good, detail in checks:
        print(("  [OK] " if good else "  [!!] ") + name + (f" —— {detail}" if detail and not good else ""))
        passed = passed and good
    print("\n自检" + ("通过" if passed else "未通过"))
    return 0 if passed else 1


if __name__ == "__main__":
    sys.exit(main())
