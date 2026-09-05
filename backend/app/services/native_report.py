"""平台原生 HTML 报告（§3.14 · B3）：XTestRunner 风格、自包含、**可事后生成**。

与另外两支报告的分工：
- ``services/html_report`` 里的 pytest-xhtml 是**执行期**插件，报告只能在 pytest 跑的
  时候写出来，事后拿 `record.logs` 补不出来（这正是用户报的「pytest-xhtml 需要改造」）；
- ``services/allure`` 那支要 Java+CLI 才生成官方 HTML；
- **这一支**只吃 `record.logs`（一串用例结果 dict），任何时候都能重画一份，于是
  「执行时没留下报告」不再是死路——报告管理页点一下就有。观感照搬 XTestRunner
  （虫师/fnng 的那套 unittest 报告）：顶部环形图 + 通过率、状态筛选、逐用例可展开卡片。

**为什么与兜底页共用这套外壳**：`html_report.build_fallback_report`（并发/降级路径的
自绘兜底页）此前自己画一套 `.case`/`.meta`，与这支必然越描越远——一边有环形图筛选、
一边还是光板列表。所以把整页外壳收到这里的 `render_report_document`，两个入口只差一条
横幅：兜底页带「非 pytest-xhtml」自报家门（§3.14 硬约束，见那边的门禁），本支不带
（它本就明写是 Prism 平台报告，不冒充谁）。逐用例明细继续复用
`report_detail.render_case_detail(mode="builtin")`，与真 pytest 报告同一个渲染器。

**为什么不塞截图查看器**：`shot_viewer_snippet()` 解决的是 pytest-xhtml 单文件报告把
截图内联成 `data:` URI、`window.open(data:)` 被浏览器拦的问题。本支的截图走
`mode="builtin"` = `/uploads/...` 真 URL，`<a target=_blank>` 直接就能开，那段查看器
在这里一次都不会触发——塞进来就是死代码，所以不塞（与兜底页历来的做法一致）。
"""
from __future__ import annotations

import math
import os
from html import escape
from typing import Any

# 只从 html_report 取路径/挂载常量（单源，别在这里另抄一份 HTML_ROOT/HTML_MOUNT，
# 否则哪天挪目录两处不同步）。html_report 反过来用本模块的 render_report_document 时
# 走的是**函数内惰性 import**，不在模块顶层，故无循环依赖。
from app.services.html_report import HTML_MOUNT, report_dir
from app.services.report_detail import (
    DETAIL_CSS,
    render_case_detail,
    render_session_fixtures,
)

# 原生报告文件名。与 pytest-xhtml 的 report.html 同住 record-{id}/ 目录、不同名，
# 因此可以并存；`html_report.purge_report` 删的是整个目录，本文件跟着一起清。
NATIVE_FILENAME = "native.html"

_BADGES = {"passed": "通过", "failed": "失败", "error": "错误", "skipped": "跳过"}

# 状态色板：与 report_detail.DETAIL_CSS 的 .atpd-b 同色系，报告上下不打架。
_STATUS_COLORS = {
    "passed": "#18a66a",
    "failed": "#e5484d",
    "error": "#a1272a",
    "skipped": "#e0982b",
}
# 筛选条的顺序与文案（「全部」永远在最前、默认选中）。
_FILTERS: tuple[tuple[str, str], ...] = (
    ("all", "全部"),
    ("passed", "通过"),
    ("failed", "失败"),
    ("error", "错误"),
    ("skipped", "跳过"),
)

# 卡片右侧的小箭头（纯 SVG，不引字体图标；[open] 时 CSS 旋 90°）。
_CHEVRON = (
    "<svg class='rpt-chev' width='13' height='13' viewBox='0 0 16 16' aria-hidden='true'>"
    "<path d='M6 4l4 4-4 4' fill='none' stroke='currentColor' stroke-width='2' "
    "stroke-linecap='round' stroke-linejoin='round'/></svg>"
)


def native_report_path(record_id: int) -> str:
    """原生报告文件的**绝对**路径（与 html_report.report_path 同一目录）。"""
    return os.path.abspath(os.path.join(report_dir(record_id), NATIVE_FILENAME))


def native_report_url(record_id: int) -> str:
    """可直接在浏览器打开的 URL（带 /html-reports 静态挂载前缀）。"""
    return f"{HTML_MOUNT}/record-{record_id}/{NATIVE_FILENAME}"


def purge_native_report(record_id: int) -> None:
    """删**单条平台原生 HTML 报告行**时，只删 native.html 这一个文件。

    绝不动同目录的 report.html（执行期 pytest-xhtml/兜底产物，归执行记录、由
    `html_report.purge_report` 在删记录时整目录清）。删记录走的是整目录 rmtree，
    连 native.html 一起带走；这里只服务「执行记录还在、单删一条原生报告行」的场景，
    故按文件粒度删。文件不在（早被删/从没生成）不算错——`os.remove` 的 OSError 咽掉。
    """
    try:
        os.remove(native_report_path(record_id))
    except OSError:
        pass


def _donut_svg(counts: dict[str, int], total: int) -> str:
    """通过/失败/错误/跳过的环形图（纯 SVG，无 ECharts/CDN，离线也能看）。

    技法：一圈灰底 + 每个非零状态叠一段 `stroke-dasharray` 的弧，`dashoffset` 累加着
    往下排；整组 `rotate(-90)` 让 12 点方向起步。total==0 时只留灰底环、不编数据。
    """
    r = 54.0
    circ = 2 * math.pi * r
    parts = [
        f"<circle cx='60' cy='60' r='{r}' fill='none' stroke='#e6eaf2' stroke-width='15'/>"
    ]
    offset = 0.0
    if total > 0:
        for status in ("passed", "failed", "error", "skipped"):
            n = counts.get(status, 0)
            if n <= 0:
                continue
            seg = circ * (n / total)
            parts.append(
                f"<circle cx='60' cy='60' r='{r}' fill='none' "
                f"stroke='{_STATUS_COLORS[status]}' stroke-width='15' "
                f"stroke-dasharray='{seg:.2f} {circ - seg:.2f}' "
                f"stroke-dashoffset='{-offset:.2f}'/>"
            )
            offset += seg
    return (
        "<svg viewBox='0 0 120 120' role='img' aria-label='用例结果分布'>"
        f"<g transform='rotate(-90 60 60)'>{''.join(parts)}</g></svg>"
    )


def _filters(counts: dict[str, int], total: int) -> str:
    out = []
    for key, label in _FILTERS:
        n = total if key == "all" else counts.get(key, 0)
        on = " on" if key == "all" else ""
        swatch = (
            f"<span class='rpt-swatch' style='background:{_STATUS_COLORS[key]}'></span>"
            if key in _STATUS_COLORS
            else ""
        )
        out.append(
            f"<button type='button' class='rpt-f rpt-f-{key}{on}' data-filter='{key}'>"
            f"{swatch}{escape(label)} <b>{n}</b></button>"
        )
    return f"<div class='rpt-filters'>{''.join(out)}</div>"


def _meta_line(meta: dict[str, Any] | None) -> str:
    """抬头下的元信息行。只渲染真有的键——缺哪项就不占位，别显示「开始 None」。

    ``meta`` 里的值必须是**已经格式化好的字符串/数字**（时间由调用方按本地时区转好，
    本模块不碰时区，见模块头）。识别的键：started / duration_ms / triggered_by / engine。
    """
    if not meta:
        return ""
    bits: list[str] = []
    started = meta.get("started")
    if started:
        bits.append(f"<span>开始 <b>{escape(str(started))}</b></span>")
    dur = meta.get("duration_ms")
    if dur is not None:
        secs = float(dur) / 1000
        shown = f"{secs:.2f}s" if secs >= 1 else f"{int(dur)}ms"
        bits.append(f"<span>耗时 <b>{escape(shown)}</b></span>")
    who = meta.get("triggered_by")
    if who:
        bits.append(f"<span>触发 <b>{escape(str(who))}</b></span>")
    engine = meta.get("engine")
    if engine:
        bits.append(f"<span>引擎 <b>{escape(str(engine))}</b></span>")
    return f"<div class='rpt-meta'>{''.join(bits)}</div>" if bits else ""


def _case_card(res: dict[str, Any], index: int) -> str:
    """一条用例一张可展开卡片。失败/错误默认展开（失败时第一眼要看的东西）。"""
    status = str(res.get("status") or "unknown")
    badge = _BADGES.get(status, status)
    name = str(res.get("name") or f"用例 {index}")
    dur = int(res.get("duration_ms") or 0)
    open_ = " open" if status in ("failed", "error") else ""
    badge_cls = f"rpt-{status}" if status in _BADGES else ""
    # mode="builtin"：截图直接用 /uploads URL；with_style=False：整页只带一份 DETAIL_CSS
    detail = render_case_detail(res, mode="builtin", with_style=False)
    return (
        f"<details class='rpt-case' data-status='{escape(status)}'{open_}>"
        f"<summary class='rpt-case-head'>"
        f"<span class='rpt-badge {badge_cls}'>{escape(badge)}</span>"
        f"<span class='rpt-name'>{escape(name)}</span>"
        f"<span class='rpt-spacer'></span>"
        f"<span class='rpt-dur'>{dur} ms</span>{_CHEVRON}"
        f"</summary>"
        f"<div class='rpt-case-body'>{detail}</div>"
        f"</details>"
    )


def render_report_document(
    *,
    record_id: int,
    name: str,
    results: list[dict[str, Any]],
    session_fixtures: list[dict[str, Any]] | None = None,
    banner_html: str = "",
    meta: dict[str, Any] | None = None,
) -> str:
    """把一次执行的结果渲染成一整页自包含 HTML（外壳）。

    ``banner_html`` 只有兜底页会传（那条「非 pytest-xhtml」横幅），本支不传。
    ``session_fixtures`` = 会话级接口夹具执行记录（§5.39/§5.43），单独一段挂在
    筛选条与用例列表之间，不挂在任何一条用例下。
    """
    counts = {"passed": 0, "failed": 0, "error": 0, "skipped": 0}
    cards: list[str] = []
    valid = [r for r in results if isinstance(r, dict)]
    for idx, res in enumerate(valid, start=1):
        status = str(res.get("status") or "unknown")
        if status in counts:
            counts[status] += 1
        cards.append(_case_card(res, idx))

    total = len(valid)
    rate = round(counts["passed"] * 100 / total) if total else 0
    safe_name = str(name or "未命名执行")
    title = f"执行 #{record_id} · {safe_name}"
    # with_style=False：整页 <style> 里已带 DETAIL_CSS
    fixture_panel = render_session_fixtures(session_fixtures, with_style=False)

    return (
        "<!doctype html><html lang='zh-CN'><head><meta charset='utf-8'>"
        "<meta name='viewport' content='width=device-width,initial-scale=1'>"
        f"<title>{escape(title)}</title>"
        f"<style>{_SHELL_CSS}{DETAIL_CSS}</style></head><body>"
        "<main class='rpt'>"
        "<header class='rpt-hero'><div class='rpt-hero-info'>"
        "<div class='rpt-kicker'>PRISM 测试报告</div>"
        f"<h1>{escape(title)}</h1>{_meta_line(meta)}"
        "</div><div class='rpt-chart'>"
        f"{_donut_svg(counts, total)}"
        f"<div class='rpt-rate'><b>{rate}%</b><span>通过率</span></div>"
        "</div></header>"
        f"{banner_html}"
        f"{_filters(counts, total)}"
        f"{fixture_panel}"
        "<section class='rpt-cases'>"
        f"{''.join(cards)}"
        "<div class='rpt-empty' data-empty style='display:none'>没有匹配该筛选的用例</div>"
        "</section>"
        "<p class='rpt-foot'>本报告由 Prism 平台按执行结果生成 · 自包含单文件，可下载、可转发</p>"
        "</main>"
        f"{_FILTER_JS}"
        "</body></html>"
    )


def build_native_report(
    record_id: int,
    name: str,
    results: list[dict[str, Any]],
    session_fixtures: list[dict[str, Any]] | None = None,
    meta: dict[str, Any] | None = None,
) -> str:
    """把 `record.logs` 画成原生 HTML 报告，落盘并返回可访问 URL。

    随时可调、可重画：不依赖执行期，这正是它相对 pytest-xhtml 的意义所在。
    """
    path = native_report_path(record_id)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    html = render_report_document(
        record_id=record_id,
        name=name,
        results=results,
        session_fixtures=session_fixtures,
        meta=meta,
    )
    with open(path, "w", encoding="utf-8") as f:
        f.write(html)
    return native_report_url(record_id)


# ---- 外壳样式 / 脚本 ------------------------------------------------------
# 类名一律 `rpt-` 前缀，与 report_detail 的 `atpd-` 分开、互不覆盖。
_SHELL_CSS = (
    "*{box-sizing:border-box}"
    "body{font:14px/1.6 system-ui,'Segoe UI',sans-serif;background:#eef1f7;color:#20242b;"
    "margin:0;padding:24px}"
    ".rpt{max-width:1100px;margin:0 auto}"
    # hero
    ".rpt-hero{display:flex;gap:24px;align-items:center;justify-content:space-between;"
    "background:linear-gradient(135deg,#243b6b 0%,#37589f 100%);color:#fff;"
    "border-radius:14px;padding:22px 28px;box-shadow:0 12px 30px #1b294d33}"
    ".rpt-hero-info{min-width:0}"
    ".rpt-kicker{font-size:12px;letter-spacing:2px;color:#b9c6ef;margin:0 0 4px}"
    ".rpt-hero h1{margin:0 0 10px;font-size:22px;font-weight:650;line-height:1.3;word-break:break-all}"
    ".rpt-meta{color:#d3ddf6;font-size:13px}"
    ".rpt-meta span{display:inline-block;margin:0 16px 2px 0}"
    ".rpt-meta b{color:#fff;font-weight:600}"
    # 环形图
    ".rpt-chart{position:relative;flex:0 0 auto;width:128px;height:128px}"
    ".rpt-chart svg{width:128px;height:128px;display:block}"
    ".rpt-rate{position:absolute;inset:0;display:flex;flex-direction:column;"
    "align-items:center;justify-content:center}"
    ".rpt-rate b{font-size:26px;font-weight:700;color:#fff;line-height:1}"
    ".rpt-rate span{font-size:12px;color:#c6d2f2;margin-top:2px}"
    # 兜底页横幅
    ".rpt-banner{background:#fff8e6;border:1px solid #f0d79a;border-left:5px solid #d99b2b;"
    "border-radius:10px;padding:12px 16px;margin:18px 0 0;color:#6b4a10;line-height:1.7}"
    ".rpt-banner b{color:#8a5a05}"
    # 筛选条
    ".rpt-filters{display:flex;flex-wrap:wrap;gap:10px;margin:18px 0 4px}"
    ".rpt-f{cursor:pointer;border:1px solid #d7dded;background:#fff;color:#4d586b;"
    "border-radius:999px;padding:6px 15px;font:inherit;font-size:13px;display:inline-flex;"
    "align-items:center;gap:6px;transition:border-color .12s,background .12s,color .12s}"
    ".rpt-f b{font-weight:700}"
    ".rpt-f:hover{border-color:#9db0d8}"
    ".rpt-swatch{width:9px;height:9px;border-radius:50%;flex:0 0 auto}"
    ".rpt-f.on{background:#2f4b8a;border-color:#2f4b8a;color:#fff}"
    ".rpt-f-passed.on{background:#18a66a;border-color:#18a66a}"
    ".rpt-f-failed.on{background:#e5484d;border-color:#e5484d}"
    ".rpt-f-error.on{background:#a1272a;border-color:#a1272a}"
    ".rpt-f-skipped.on{background:#e0982b;border-color:#e0982b}"
    # 用例卡片
    ".rpt-cases{margin:14px 0 0}"
    ".rpt-case{background:#fff;border:1px solid #e3e7ef;border-left:4px solid #9aa4b2;"
    "border-radius:10px;margin:10px 0;box-shadow:0 2px 8px #17203310;overflow:hidden}"
    ".rpt-case[data-status=passed]{border-left-color:#18a66a}"
    ".rpt-case[data-status=failed]{border-left-color:#e5484d}"
    ".rpt-case[data-status=error]{border-left-color:#a1272a}"
    ".rpt-case[data-status=skipped]{border-left-color:#e0982b}"
    ".rpt-case-head{cursor:pointer;display:flex;align-items:center;gap:12px;padding:13px 18px;"
    "list-style:none;user-select:none}"
    ".rpt-case-head::-webkit-details-marker{display:none}"
    ".rpt-case-head:hover{background:#f8fafd}"
    ".rpt-badge{flex:0 0 auto;border-radius:999px;padding:2px 11px;font-size:12px;"
    "background:#eef1f6;color:#4d586b}"
    ".rpt-badge.rpt-passed{background:#e4f7ed;color:#087443}"
    ".rpt-badge.rpt-failed{background:#fdeaea;color:#c02626}"
    ".rpt-badge.rpt-error{background:#fbe4e4;color:#8f1f1f}"
    ".rpt-badge.rpt-skipped{background:#fdf3e2;color:#8a5a05}"
    ".rpt-name{font-weight:600;font-size:15px;color:#20242b;word-break:break-all}"
    ".rpt-spacer{flex:1 1 auto}"
    ".rpt-dur{color:#8a95a8;font-size:13px;white-space:nowrap;font-family:ui-monospace,Consolas,monospace}"
    ".rpt-chev{color:#b3bccb;flex:0 0 auto;transition:transform .15s}"
    ".rpt-case[open] .rpt-chev{transform:rotate(90deg)}"
    ".rpt-case-body{padding:4px 18px 16px;border-top:1px solid #eef1f6}"
    ".rpt-empty{color:#8a95a8;text-align:center;padding:36px;background:#fff;"
    "border:1px dashed #d7dded;border-radius:10px;margin:12px 0}"
    ".rpt-foot{color:#9aa4b2;font-size:12px;text-align:center;margin:22px 0 0}"
)

# 状态筛选：纯原生 JS，无依赖。按 data-status 显隐卡片，顺带处理「筛完一个不剩」的提示。
# 注意：整段里绝不能出现字面量 </script>，否则注进 HTML 会把页面撕开（与查看器同款讲究）。
_FILTER_JS = (
    "<script>(function(){"
    "var btns=[].slice.call(document.querySelectorAll('.rpt-f'));"
    "var cases=[].slice.call(document.querySelectorAll('.rpt-case'));"
    "var hint=document.querySelector('[data-empty]');"
    "function apply(f){var shown=0;"
    "cases.forEach(function(c){var v=(f==='all'||c.getAttribute('data-status')===f);"
    "c.style.display=v?'':'none';if(v){shown++;}});"
    "btns.forEach(function(b){b.classList.toggle('on',b.getAttribute('data-filter')===f);});"
    "if(hint){hint.style.display=shown?'none':'';}}"
    "btns.forEach(function(b){b.addEventListener('click',function(){"
    "apply(b.getAttribute('data-filter'));});});"
    "})();</script>"
)
