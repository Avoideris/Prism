"""HTML 测试报告（§3.14）：pytest-xhtml 落地路径 + 非 pytest 路径的平台自绘兜底。

与 `services/allure.py` 并存：allure 存 allure-results（要 Java+CLI），这支是执行期 pytest-xhtml 写的单文件 HTML。
pytest-xhtml 是执行期插件、事后补不出来，只有 workers==1 且 pytest 可用时才走 pytest；
其余路径用平台自己的 results 画兜底页，页首横幅明写「非 pytest-xhtml」（报告来源不能含糊）。
"""
from __future__ import annotations

import os
import re
import shutil
from html import escape
from typing import Any

from app.services.report_detail import (
    SESSION_FIXTURE_MARKER,
    SHOT_VIEWER_MARKER,
    render_session_fixtures,
    shot_viewer_snippet,
)


# 报告定制样式的幂等标记：与 SHOT_VIEWER_MARKER / SESSION_FIXTURE_MARKER 同模式
REPORT_CUSTOM_CSS_MARKER = 'data-atpd="report-custom-css"'

# 定制样式文件（相对后端根目录）。追加在 pytest-xhtml 默认样式之后，
# 用于覆盖插件默认样式（如统一卡片标题栏与表头的视觉尺寸）。
_CUSTOM_CSS_PATH = os.path.join(
    os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))),
    "resources",
    "report-custom.css",
)

# 报告根目录（相对后端工作目录）。main.py 会把此目录挂载到 /html-reports，
# 因此对外给的 URL 必须以 /html-reports/ 前缀，否则前端打开会 404。
HTML_ROOT = os.path.join("reports_output", "html")
# 静态挂载点（与 main.py 中的 app.mount 名称保持一致）
HTML_MOUNT = "/html-reports"

# 报告类型（落库进 ExecutionRecord.report_html_kind / TestReport.report_type）：
#   xhtml   —— 真 pytest-xhtml 产物
#   builtin —— 平台自绘兜底页
KIND_XHTML = "xhtml"
KIND_BUILTIN = "builtin"

# engine → 「为什么这次没有 pytest-xhtml 报告」。engine 名来自 run_session 的返回值。
FALLBACK_REASONS = {
    # 文案里不写裸的 ">"：这几句要进 HTML，escape() 会把它变成 &gt;，
    # 页面上读着没事，但基线/取证脚本按原文断言就会莫名对不上
    "pytest-compatible-threaded": "本次执行的 workers 大于 1，走平台线程池并发，不经 pytest",
    "direct": "本机未安装 pytest，本次执行降级为直跑",
    "none": "本次执行没有可跑的执行项",
    # 会话级接口夹具（§5.39）前置失败：压根没进引擎，具体是哪个夹具挂了写在
    # 每条用例的 error 里与执行提示（notes）里，这里只说明为什么没有真报告
    "fixture-aborted": "会话级接口夹具前置失败，本次执行未进入 pytest，未发出任何用例请求",
}
DEFAULT_FALLBACK_REASON = "本机未安装 pytest-xhtml，无法在执行期产出 HTML 报告"


def report_dir(record_id: int) -> str:
    """某次执行的报告目录（相对后端工作目录）。"""
    return os.path.join(HTML_ROOT, f"record-{record_id}")


def report_path(record_id: int) -> str:
    """报告文件的**绝对**路径。

    pytest-xhtml 内部是 `Path.cwd() / report_path`，喂相对路径会跟着进程 CWD 漂
    （uvicorn 的工作目录未必是 backend/），所以这里统一给绝对路径。
    """
    return os.path.abspath(os.path.join(report_dir(record_id), "report.html"))


def report_url(record_id: int) -> str:
    """可直接在浏览器打开的 URL（带静态挂载前缀）。"""
    return f"{HTML_MOUNT}/record-{record_id}/report.html"


def fallback_reason(engine: str | None) -> str:
    """把 engine 名翻成人话，写进兜底页的横幅里。"""
    return FALLBACK_REASONS.get(engine or "", DEFAULT_FALLBACK_REASON)


def build_fallback_report(
    record_id: int,
    name: str,
    results: list[dict[str, Any]],
    reason: str,
    session_fixtures: list[dict[str, Any]] | None = None,
) -> str:
    """给非 pytest 路径画一份兜底 HTML，返回可访问 URL。

    页面外壳与「平台原生报告」**共用同一套**（见 `native_report.render_report_document`：
    环形图 + 通过率 + 状态筛选 + 逐用例可展开卡片），只多一条**自报家门**的横幅——
    pytest-xhtml 是执行期插件，并发/降级路径压根不经它，这页是平台按结果自己画的。
    横幅明写「非 pytest-xhtml」是 §3.14 的硬约束：否则用户会把自绘页当成 pytest 产物读。

    两支从前各画一套外壳，必然越描越远（一边有环形图筛选、一边光板列表）；收成一套后
    观感一致，差异只剩这条横幅。逐用例明细仍复用 `render_case_detail(mode="builtin")`。

    ``session_fixtures`` = 会话档夹具的执行记录（`ExecSession.session_fixture_records`），
    不属于任何一条用例，单独一段。
    """
    # 惰性 import 破环：native_report 顶层 import 了本模块的 report_dir/HTML_MOUNT，
    # 若这里也在顶层 import 它就成环。放到函数内，两个方向都能先各自加载完。
    from app.services.native_report import render_report_document

    path = report_path(record_id)
    os.makedirs(os.path.dirname(path), exist_ok=True)

    banner = (
        "<div class='rpt-banner'><b>平台自绘报告 · 非 pytest-xhtml。</b><br>"
        f"原因：{escape(reason)}。<br>"
        "pytest-xhtml 是执行期插件，报告只能在 pytest 跑的时候产出；这一页是平台按执行"
        "结果自己画的，样式与字段都不等同于 pytest-xhtml 报告。"
        # 指路要指到界面上真有的那个控件（新建执行里的「并发线程」下拉），
        # 顺带给出 API 侧的字段名，两边都能对上
        "想要真报告，把新建执行里的「并发线程」设为 1（API 的 workers=1）重跑即可。</div>"
    )
    html = render_report_document(
        record_id=record_id,
        name=name,
        results=results,
        session_fixtures=session_fixtures,
        banner_html=banner,
    )
    with open(path, "w", encoding="utf-8") as f:
        f.write(html)
    return report_url(record_id)


def _insert_session_fixtures(html: str, panel: str) -> str:
    """把会话级夹具面板插进 pytest-xhtml 报告的正文顶部。

    落点按"越具体越优先"退：`</header>`（插件的 hero 头之后，读着最像报告的一部分）→
    `<body …>` 之后 → 整页开头。第三方模板将来改结构时，最差也只是位置不好看，
    不会丢内容——这段是报告里唯一记着"会话档夹具跑没跑"的地方，丢了就回到报障那天。
    """
    lowered = html.lower()
    at = lowered.find("</header>")
    if at >= 0:
        at += len("</header>")
    else:
        m = re.search(r"<body[^>]*>", html, re.IGNORECASE)
        at = m.end() if m else 0
    return html[:at] + panel + html[at:]



def _custom_css_snippet() -> str:
    """把 resources/report-custom.css 包成 <style> 块（带幂等标记）。

    文件不存在/读不出就返回空串——定制样式是锦上添花，不该让报告修补失败。
    """
    try:
        with open(_CUSTOM_CSS_PATH, "r", encoding="utf-8") as f:
            css = f.read().strip()
    except OSError:
        return ""
    if not css:
        return ""
    return "<style " + REPORT_CUSTOM_CSS_MARKER + ">" + chr(10) + css + chr(10) + "</style>"


def patch_xhtml_report(path: str, session_fixtures: list[dict[str, Any]] | None = None) -> bool:
    """给 pytest-xhtml 落盘的报告补三样东西，返回是否真改了文件。

    **① 截图查看器。** 为什么要事后补：报告用 `--self-contained-html` 出，截图被内联成
    `data:image/png;base64,...`，而插件点击截图的处理是
    `window.open(那串 data URI, '_blank')`——浏览器从 Chrome 60 / Firefox 59 起
    就禁止把**顶层窗口**导航到 data: URL，于是「点截图跳转页面显示错误」。

    补在**产物**上而不是补插件：pytest-xhtml 是第三方依赖，改
    `site-packages/pytest_xhtml/resources/app.js` 一次 `pip install` 就没了，
    换台机器更是根本不存在。也不能靠附件夹带脚本——附件是
    `insertAdjacentHTML` 插进去的，那样插入的 `<script>` 浏览器**不会执行**。

    **② 会话级夹具面板（§5.43）。** 也只能事后补，但原因是**时序**而非模板：会话档
    teardown 跑在 `run_session` 的 finally 里，那会儿 pytest 早把报告写完了，
    执行期插件再怎么收编也拿不到它。

    **③ 定制样式。** `resources/report-custom.css` 里的覆盖规则（如统一卡片标题栏
    与表头的视觉尺寸）。同样补在产物上：插件的 style.css 是第三方依赖，改一次
    pip install 就没；而报告是静态文件，追加一个 <style> 块就永久生效。

    幂等：两样各认自己的标记（`SHOT_VIEWER_MARKER` / `SESSION_FIXTURE_MARKER`），
    **分别判**——共用一个标记的话，第二样就永远补不进已经补过第一样的报告。
    改不动就返回 False 不抬异常：报告本体已经落盘可看，为一个查看器把整次
    执行的收尾流程搞失败不划算（调用方 `_attach_html_report` 也是这个口径）。
    """
    try:
        with open(path, "r", encoding="utf-8") as f:
            html = f.read()
    except OSError:
        return False

    patched = html
    if SHOT_VIEWER_MARKER not in patched:
        snippet = shot_viewer_snippet()
        at = patched.lower().rfind("</body>")
        # 没有 </body> 也要补上（插件模板变了、或将来出片段式报告），追加在末尾同样生效：
        # 脚本自己带了 DOMContentLoaded 兜底，不依赖被插的位置有没有 body。
        patched = patched[:at] + snippet + patched[at:] if at >= 0 else patched + snippet

    if REPORT_CUSTOM_CSS_MARKER not in patched:
        css_snippet = _custom_css_snippet()
        if css_snippet:
            # 插在 </head> 前（插件默认样式之后，同优先级后者胜）；
            # 没有 </head> 就退到 </body> 前（HTML5 允许 body 内 style），再退到末尾。
            at = patched.lower().rfind("</head>")
            if at < 0:
                at = patched.lower().rfind("</body>")
            patched = patched[:at] + css_snippet + patched[at:] if at >= 0 else patched + css_snippet

    if SESSION_FIXTURE_MARKER not in patched:
        # with_style=True：这页是第三方模板，没有 atpd-* 样式
        panel = render_session_fixtures(session_fixtures, with_style=True)
        if panel:
            patched = _insert_session_fixtures(patched, panel)

    if patched == html:
        return False

    try:
        with open(path, "w", encoding="utf-8") as f:
            f.write(patched)
    except OSError:
        return False
    return True


def purge_report(record_id: int) -> None:
    """删执行记录时一并清掉报告目录（报告是记录的附属产物，不该留成孤儿）。"""
    shutil.rmtree(report_dir(record_id), ignore_errors=True)
