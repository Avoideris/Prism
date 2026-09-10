"""性能压测报告（§3.15 · B1）：汇总卡片 + 逐秒时序图，纯 SVG、自包含、可随时重画。

与 native_report（功能测试报告）分工一致：只吃一次压测的 metrics（`PerfResult.metrics`
里那份 JSON，含 `summarize` 落的 `timeline`），任何时候都能重画一份——「压测时没留报告」
不再是死路，性能测试页点一下就有。观感沿用 native_report 的外壳（同款渐变抬头/卡片/配色），
但类名用 `pf-` 前缀、图表是**逐秒时序**（RPS / 响应时间 / 并发用户）而非用例卡片，所以不复用
那套 `.rpt-` case CSS，另写一套精简样式。

**不引 ECharts/CDN**：与 native_report 同一条硬约束——报告要能下载、离线、转发后还能看，
所以时序图是手绘 SVG（折线 + 柱状 + 网格），一个外链都不带。

**时序数据的诚实退化**：`timeline` 只有在样本带 ts、且 summarize 拿到 start_ts 时才建得出来
（见 locust_runner.summarize）。早于这次改造存下的历史记录没有 timeline——那时如实挂一条
横幅「此记录早于逐秒采集、仅有汇总指标」并跳过时序图，不编一条平的假曲线出来。
"""
from __future__ import annotations

import os
import shutil
from html import escape
from typing import Any

# 报告根目录与静态挂载前缀（main.py 按这两个常量挂 StaticFiles，别在别处另抄一份）。
PERF_ROOT = os.path.join("reports_output", "perf")
PERF_MOUNT = "/perf-reports"
PERF_FILENAME = "report.html"

# 与 native_report._STATUS_COLORS / DETAIL_CSS 同色系，多份报告并排看不打架。
_C_RPS = "#37589f"      # 蓝：吞吐
_C_RT = "#e0982b"       # 橙：响应时间
_C_USERS = "#18a66a"    # 绿：并发用户
_C_ERR = "#e5484d"      # 红：错误
_GRID = "#e6eaf2"
_AXIS = "#8a95a8"


def perf_report_dir(result_id: int) -> str:
    """一次压测结果的报告目录（绝对路径）。"""
    return os.path.abspath(os.path.join(PERF_ROOT, f"result-{result_id}"))


def perf_report_path(result_id: int) -> str:
    """报告 HTML 文件的绝对路径。"""
    return os.path.join(perf_report_dir(result_id), PERF_FILENAME)


def perf_report_url(result_id: int) -> str:
    """可直接在浏览器打开的 URL（带 /perf-reports 静态挂载前缀）。"""
    return f"{PERF_MOUNT}/result-{result_id}/{PERF_FILENAME}"


def purge_perf_report(result_id: int) -> None:
    """删掉一次结果的报告目录。删压测结果时同步调用，别在磁盘上留孤儿报告
    （SQLite 会复用 id，孤儿报告会被下一个撞上同 id 的结果当成自己的读出来）。"""
    shutil.rmtree(perf_report_dir(result_id), ignore_errors=True)


# ---- 数值格式化 -----------------------------------------------------------
def _num(v: Any, digits: int = 2) -> str:
    """展示用格式化：None/NaN → “—”；否则按位数（0 位取整）。与前端指标卡同口径。"""
    if v is None:
        return "—"
    try:
        f = float(v)
    except (TypeError, ValueError):
        return "—"
    if f != f:  # NaN
        return "—"
    return str(int(round(f))) if digits == 0 else f"{f:.{digits}f}"


def _tick_label(v: float) -> str:
    """坐标轴刻度：整数就不带小数，否则留一位。"""
    return str(int(round(v))) if abs(v - round(v)) < 1e-9 else f"{v:.1f}"


def _short_api_name(name: str) -> str:
    """逐接口明细里展示的接口名：把 `http(s)://` 前缀去掉。

    两个原因：(1) 报告有一条硬约束——整份 HTML 不含任何 `http://`/`https://`（否则
    自包含门禁判它引了外链），而接口 name 是「METHOD http://host/path」，直接渲染就破了这条；
    (2) 去掉 scheme 后「GET host/path」更短更好读。host/path 里不含 `://`，去前缀即净。"""
    method, _, url = str(name).partition(" ")
    for sch in ("https://", "http://"):
        if url.startswith(sch):
            url = url[len(sch):]
            break
    return f"{method} {url}".strip() if url else str(name)


def _nice_max(v: float) -> float:
    """把峰值向上取到“漂亮”的坐标轴上限（1/2/2.5/5/10 × 10^k），刻度不至于是 7.3 这种。"""
    if v <= 0:
        return 1.0
    mag = 1.0
    x = float(v)
    while x >= 10:
        x /= 10
        mag *= 10
    while x < 1:
        x *= 10
        mag /= 10
    for step in (1, 2, 2.5, 5, 10):
        if x <= step:
            return step * mag
    return 10 * mag


# ---- SVG 时序图 -----------------------------------------------------------
# 画布与内边距：viewBox 固定，外层 svg{width:100%} 自适应容器宽度。
_VW, _VH = 900, 250
_PL, _PR, _PT, _PB = 54, 18, 16, 32
_PW = _VW - _PL - _PR
_PH = _VH - _PT - _PB


def _x_of(i: int, n: int, *, band: bool) -> float:
    """第 i 个点的横坐标。band=True 时取柱心（等宽分带），否则取折线锚点（首尾贴边）。"""
    if band:
        return _PL + (i + 0.5) * (_PW / max(1, n))
    if n <= 1:
        return _PL + _PW / 2
    return _PL + i * (_PW / (n - 1))


def _y_of(v: float, ymax: float) -> float:
    return _PT + _PH - (v / ymax) * _PH if ymax > 0 else _PT + _PH


def _grid_and_axes(ymax: float, seconds: list[int]) -> str:
    """4 格横向网格 + y 轴刻度值 + x 轴秒标（点多时抽稀到 ~8 个）。"""
    parts: list[str] = []
    for k in range(5):  # 0, ¼, ½, ¾, 1
        v = ymax * k / 4
        y = _y_of(v, ymax if ymax > 0 else 1)
        parts.append(
            f"<line x1='{_PL}' y1='{y:.1f}' x2='{_PL + _PW}' y2='{y:.1f}' "
            f"stroke='{_GRID}' stroke-width='1'/>"
        )
        parts.append(
            f"<text x='{_PL - 8}' y='{y + 3.5:.1f}' text-anchor='end' "
            f"font-size='11' fill='{_AXIS}'>{escape(_tick_label(v))}</text>"
        )
    n = len(seconds)
    step = 1 if n <= 12 else -(-n // 8)  # ceil(n/8)
    for i, sec in enumerate(seconds):
        if i % step and i != n - 1:
            continue
        x = _x_of(i, n, band=False)
        parts.append(
            f"<text x='{x:.1f}' y='{_PT + _PH + 20}' text-anchor='middle' "
            f"font-size='11' fill='{_AXIS}'>{sec}s</text>"
        )
    return "".join(parts)


def _chart(title: str, subtitle: str, seconds: list[int], values: list[float],
           *, color: str, kind: str) -> str:
    """一张时序图卡片。kind: 'bar'（柱）| 'line'（折线带面积）。"""
    ymax = _nice_max(max(values) if values else 0)
    n = len(seconds)
    body: list[str] = [_grid_and_axes(ymax, seconds)]

    if kind == "bar":
        band = _PW / max(1, n)
        bw = band * 0.68
        for i, v in enumerate(values):
            cx = _x_of(i, n, band=True)
            y = _y_of(v, ymax)
            h = _PT + _PH - y
            body.append(
                f"<rect x='{cx - bw / 2:.1f}' y='{y:.1f}' width='{bw:.1f}' "
                f"height='{max(0, h):.1f}' rx='1.5' fill='{color}' opacity='0.85'/>"
            )
    else:  # line + 半透明面积
        pts = [(_x_of(i, n, band=False), _y_of(v, ymax)) for i, v in enumerate(values)]
        if pts:
            poly = " ".join(f"{x:.1f},{y:.1f}" for x, y in pts)
            base_y = _PT + _PH
            area = (f"{pts[0][0]:.1f},{base_y:.1f} " + poly +
                    f" {pts[-1][0]:.1f},{base_y:.1f}")
            body.append(f"<polygon points='{area}' fill='{color}' opacity='0.12'/>")
            body.append(
                f"<polyline points='{poly}' fill='none' stroke='{color}' "
                f"stroke-width='2.2' stroke-linejoin='round' stroke-linecap='round'/>"
            )
            # 点少时点上圆点，便于逐秒读数；点多则省略免糊
            if n <= 20:
                for x, y in pts:
                    body.append(f"<circle cx='{x:.1f}' cy='{y:.1f}' r='2.6' fill='{color}'/>")

    svg = (
        f"<svg viewBox='0 0 {_VW} {_VH}' role='img' "
        f"aria-label='{escape(title)}' preserveAspectRatio='none'>{''.join(body)}</svg>"
    )
    return (
        "<section class='pf-chart'>"
        f"<h3>{escape(title)}</h3><p class='sub'>{escape(subtitle)}</p>{svg}"
        "</section>"
    )


def _cat_bar_chart(title: str, subtitle: str, labels: list[str], values: list[float],
                   *, color: str, value_digits: int = 2) -> str:
    """分类柱状图：x 轴是**类目**（分位名 / 延迟区间）而非秒，另走一套，不动时序 `_chart`。

    类目 ≤10 个时每根柱标出数值、x 轴标全部类目；更多（直方图 12 桶）则省略数值、
    x 轴标抽稀到 ~8 个，免糊。
    """
    ymax = _nice_max(max(values) if values else 0)
    n = len(labels)
    parts: list[str] = []
    for k in range(5):  # y 轴 4 格网格 + 刻度值（与 _grid_and_axes 的 y 部分同款）
        v = ymax * k / 4
        y = _y_of(v, ymax if ymax > 0 else 1)
        parts.append(
            f"<line x1='{_PL}' y1='{y:.1f}' x2='{_PL + _PW}' y2='{y:.1f}' "
            f"stroke='{_GRID}' stroke-width='1'/>"
        )
        parts.append(
            f"<text x='{_PL - 8}' y='{y + 3.5:.1f}' text-anchor='end' "
            f"font-size='11' fill='{_AXIS}'>{escape(_tick_label(v))}</text>"
        )
    band = _PW / max(1, n)
    bw = band * 0.6
    show_values = n <= 10
    label_step = 1 if n <= 10 else -(-n // 8)  # ceil(n/8)
    for i, v in enumerate(values):
        cx = _x_of(i, n, band=True)
        y = _y_of(v, ymax)
        h = _PT + _PH - y
        parts.append(
            f"<rect x='{cx - bw / 2:.1f}' y='{y:.1f}' width='{bw:.1f}' "
            f"height='{max(0, h):.1f}' rx='1.5' fill='{color}' opacity='0.85'/>"
        )
        if show_values and v:
            parts.append(
                f"<text x='{cx:.1f}' y='{y - 4:.1f}' text-anchor='middle' "
                f"font-size='10' fill='{_AXIS}'>{escape(_num(v, value_digits))}</text>"
            )
        if i % label_step == 0 or i == n - 1:
            parts.append(
                f"<text x='{cx:.1f}' y='{_PT + _PH + 20}' text-anchor='middle' "
                f"font-size='11' fill='{_AXIS}'>{escape(labels[i])}</text>"
            )
    svg = (
        f"<svg viewBox='0 0 {_VW} {_VH}' role='img' aria-label='{escape(title)}' "
        f"preserveAspectRatio='none'>{''.join(parts)}</svg>"
    )
    return (
        "<section class='pf-chart'>"
        f"<h3>{escape(title)}</h3><p class='sub'>{escape(subtitle)}</p>{svg}"
        "</section>"
    )


# ---- 汇总卡片 / 元信息 ----------------------------------------------------
def _cards(m: dict[str, Any]) -> str:
    cpu = m.get("cpu_used")
    cpu_unit = "%" if cpu is not None else (m.get("cpu_source") or "未采集")
    specs = [
        ("总请求", _num(m.get("total"), 0), "次"),
        ("事务处理速度", _num(m.get("tps")), "req/s"),
        ("并发量", _num(m.get("concurrency"), 0), "并发"),
        ("平均响应", _num(m.get("avg_rt_ms")), "ms"),
        ("P95 响应", _num(m.get("p95_ms")), "ms"),
        ("最小 / 最大", f"{_num(m.get('min_ms'))} / {_num(m.get('max_ms'))}", "ms"),
        ("错误率", _num(m.get("error_rate")), "%"),
        ("服务器 CPU", _num(cpu, 1) if cpu is not None else "—", cpu_unit),
    ]
    cards = "".join(
        f"<div class='pf-card'><div class='k'>{escape(k)}</div>"
        f"<div class='v'>{escape(str(v))}<span class='u'>{escape(str(u))}</span></div></div>"
        for k, v, u in specs
    )
    return f"<div class='pf-cards'>{cards}</div>"


def _meta_line(m: dict[str, Any], meta: dict[str, Any] | None) -> str:
    bits: list[str] = []
    started = (meta or {}).get("started")
    if started:
        bits.append(f"<span>开始 <b>{escape(str(started))}</b></span>")
    if m.get("engine"):
        bits.append(f"<span>引擎 <b>{escape(str(m['engine']))}</b></span>")
    if m.get("concurrency") is not None:
        cfg = m.get("configured_users")
        cfg_txt = f" / 配置 {escape(str(cfg))}" if cfg not in (None, m.get("concurrency")) else ""
        bits.append(f"<span>并发 <b>{escape(str(m['concurrency']))}{cfg_txt}</b></span>")
    if m.get("spawn_rate") is not None:
        bits.append(f"<span>每秒启动 <b>{escape(str(m['spawn_rate']))}</b></span>")
    if m.get("ramp_sec") is not None:
        bits.append(f"<span>加压 <b>{_num(m.get('ramp_sec'), 1)}s</b></span>")
    if m.get("elapsed_sec") is not None:
        bits.append(f"<span>持续 <b>{_num(m.get('elapsed_sec'), 1)}s</b></span>")
    return f"<div class='pf-meta'>{''.join(bits)}</div>" if bits else ""


def _banners(m: dict[str, Any]) -> str:
    """加压未跑完 / 引擎降级——两条要如实说清（与前端指标区那行同口径）。"""
    out: list[str] = []
    if m.get("ramp_incomplete"):
        out.append(
            "<div class='pf-banner'>⚠ <b>加压未跑完</b>：按每秒启动 "
            f"{escape(str(m.get('spawn_rate')))} 加压到配置的 "
            f"{escape(str(m.get('configured_users')))} 并发需要 "
            f"{_num(m.get('ramp_sec'), 1)}s，超过持续时间——本次<b>未压到满并发</b>，"
            "上方「并发量」是真正起来的峰值，勿按配置并发解读。</div>"
        )
    note = m.get("engine_note")
    if note:
        out.append(f"<div class='pf-banner'>⚠ {escape(str(note))}</div>")
    return "".join(out)


def _charts(m: dict[str, Any]) -> str:
    timeline = m.get("timeline") or []
    if not timeline:
        return (
            "<div class='pf-banner'>此记录早于逐秒时序采集，仅有上方汇总指标——"
            "重新压测一次即可得到 RPS / 响应时间 / 并发的时序图。</div>"
        )
    secs = [int(p.get("sec", i)) for i, p in enumerate(timeline)]
    rps = [float(p.get("rps", 0)) for p in timeline]
    rt = [float(p.get("avg_rt_ms", 0)) for p in timeline]
    users = [float(p.get("users", 0)) for p in timeline]
    errs = [float(p.get("errors", 0)) for p in timeline]

    peak_rps = max(rps) if rps else 0
    peak_rt = max(rt) if rt else 0
    peak_users = max(users) if users else 0
    charts = [
        _chart("每秒请求数（RPS）", f"峰值 {_num(peak_rps, 0)} req/s · 逐秒完成的请求数",
                secs, rps, color=_C_RPS, kind="bar"),
        _chart("响应时间", f"峰值 {_num(peak_rt)} ms · 每秒平均响应时间",
                secs, rt, color=_C_RT, kind="line"),
        _chart("并发用户", f"峰值 {_num(peak_users, 0)} · 按加压节奏在场的并发（夹到真起来的峰值）",
                secs, users, color=_C_USERS, kind="line"),
    ]
    if sum(errs) > 0:
        charts.append(
            _chart("错误数", f"共 {_num(sum(errs), 0)} 个失败请求 · 逐秒分布",
                   secs, errs, color=_C_ERR, kind="bar")
        )
    return "".join(charts)


def _distribution_charts(m: dict[str, Any]) -> str:
    """响应时间的两张分布图：分位（P50/P90/P95/P99）+ 延迟直方图。

    只在 metrics 带对应字段时才画（早于这次改造的历史记录没有 → 跳过，与时序图同样退化）。
    时序图看「随时间怎么变」，这两张看「响应时间本身怎么分布」——性能报告缺了后者
    只能算个吞吐曲线，谈不上分析长尾。
    """
    out: list[str] = []
    pcts = m.get("percentiles") or []
    if pcts:
        labels = [str(p.get("label", "")) for p in pcts]
        vals = [float(p.get("ms", 0)) for p in pcts]
        worst = vals[-1] if vals else 0  # 末项按约定是最高分位（P99）
        out.append(_cat_bar_chart(
            "响应时间分位", f"P99 {_num(worst)} ms · 分位越靠右越接近最坏情况",
            labels, vals, color=_C_RT))
    hist = m.get("latency_hist") or []
    if hist:
        labels = [_tick_label(float(b.get("lo", 0))) for b in hist]
        vals = [float(b.get("count", 0)) for b in hist]
        lo = float(hist[0].get("lo", 0))
        hi = float(hist[-1].get("hi", 0))
        out.append(_cat_bar_chart(
            "延迟分布", f"{_num(lo)}–{_num(hi)} ms 分成若干区间的请求数 · 看长尾集中在哪",
            labels, vals, color=_C_RPS, value_digits=0))
    return "".join(out)


def _per_api_table(m: dict[str, Any]) -> str:
    """逐接口明细表：多接口线程组是轮转压的，这张表看得出哪个接口拖了后腿。

    只在 metrics 带 `per_api` 时才画（历史记录没有 → 跳过）。接口名去掉 scheme
    （见 _short_api_name：整份报告不许含 http(s)://，否则自包含门禁判它引了外链）。
    """
    rows = m.get("per_api") or []
    if not rows:
        return ""
    trs: list[str] = []
    for r in rows:
        er = float(r.get("error_rate", 0) or 0)
        er_cls = "num err" if er > 0 else "num"
        trs.append(
            "<tr>"
            f"<td>{escape(_short_api_name(str(r.get('name', ''))))}</td>"
            f"<td class='num'>{_num(r.get('count'), 0)}</td>"
            f"<td class='num'>{_num(r.get('avg_rt_ms'))}</td>"
            f"<td class='num'>{_num(r.get('p95_ms'))}</td>"
            f"<td class='{er_cls}'>{_num(er)}%</td>"
            "</tr>"
        )
    return (
        "<section class='pf-table'><h3>逐接口明细</h3>"
        "<table><thead><tr>"
        "<th>接口</th><th class='num'>请求数</th><th class='num'>平均 (ms)</th>"
        "<th class='num'>P95 (ms)</th><th class='num'>错误率</th>"
        f"</tr></thead><tbody>{''.join(trs)}</tbody></table></section>"
    )




def _request_samples_section(m: dict[str, Any]) -> str:
    """请求历史区（View Results Tree 对标）：每条请求的名称/请求头/参数/体/状态码/
    响应体/断言明细——"成没成功"与"为什么失败"在这张表里自己说话。

    metrics.request_samples 每条 = {ts, name, method, url, req_headers, req_params,
    req_body, status_code, resp_body, rt_ms, ok, err?, assertions?}。
    上限 100 条（采集侧），这里折叠成交互式 <details>：默认收起、点开看单条详情；
    失败请求排前面并标红。无样本（历史记录）诚实跳过。
    """
    rows = m.get("request_samples") or []
    if not rows:
        return ""
    ordered = sorted(rows, key=lambda r: (1 if r.get("ok") else 0, -(r.get("rt_ms") or 0)))
    items: list[str] = []
    for i, r in enumerate(ordered[:50]):  # 报告页面渲染上限（明细已截断，50 条可读性优先）
        ok = bool(r.get("ok"))
        badge = "<span style='color:#188038;font-weight:600'>✔ 成功</span>" if ok             else "<span style='color:#e5484d;font-weight:600'>✘ 失败</span>"
        err_html = (
            f"<div class='rs-line'><b>错误：</b>"
            f"<span style='color:#e5484d'>{escape(str(r.get('err')))}</span></div>"
            if r.get("err") else ""
        )
        assertions = r.get("assertions") or []
        a_rows = "".join(
            "<tr>"
            f"<td>{escape(str(a.get('type') or ''))}</td>"
            f"<td>{escape(str(a.get('expected')))}</td>"
            f"<td>{escape(str(a.get('actual')))}</td>"
            f"<td style='color:{'#188038' if a.get('status') == 'passed' else '#e5484d'};"
            f"font-weight:600'>{a.get('status') or ''}</td>"
            f"<td>{escape(str(a.get('error') or ''))}</td>"
            "</tr>"
            for a in assertions
        )
        a_block = (
            "<div class='rs-line'><b>断言明细：</b>"
            "<table style='width:100%;margin-top:4px;border-collapse:collapse'>"
            "<tr style='text-align:left;color:#6b7686'>"
            "<th style='padding:2px 6px'>类型</th><th style='padding:2px 6px'>期望</th>"
            "<th style='padding:2px 6px'>实际</th><th style='padding:2px 6px'>结果</th>"
            "<th style='padding:2px 6px'>说明</th></tr>"
            f"{a_rows}</table></div>"
            if assertions else ""
        )
        title = (
            f"{'✘' if not ok else '✔'} {escape(str(r.get('name', '')))} · "
            f"{escape(str(r.get('method', '')))} · {r.get('status_code') or '—'} · "
            f"{r.get('rt_ms') or 0}ms"
        )
        color = "#e5484d" if not ok else "#20242b"
        items.append(
            f"<details{' open' if not ok and i < 3 else ''}>"
            f"<summary style='color:{color};cursor:pointer;padding:4px 0'>{title} {badge}</summary>"
            f"<div style='padding:6px 10px;background:#f8f9fa;border-radius:6px;margin:4px 0'>"
            f"<div class='rs-line'><b>请求头：</b>"
            f"<pre class='rs-pre'>{escape(json_dump_pretty(r.get('req_headers')))}</pre></div>"
            f"<div class='rs-line'><b>参数：</b>"
            f"<pre class='rs-pre'>{escape(json_dump_pretty(r.get('req_params')))}</pre></div>"
            f"<div class='rs-line'><b>请求体：</b><pre class='rs-pre'>{escape(str(r.get('req_body') or ''))}</pre></div>"
            f"<div class='rs-line'><b>响应体：</b><pre class='rs-pre'>{escape(str(r.get('resp_body') or ''))}</pre></div>"
            f"{err_html}{a_block}"
            f"</div></details>"
        )
    return (
        "<section class='pf-table' id='request-history'><h3>请求历史（前 50 条，失败优先）</h3>"
        "<p style='color:#6b7686;font-size:12px;margin:4px 0 8px'>"
        "点开任意一条看请求头/参数/请求体/响应体与断言明细——成功与失败都留了样本。</p>"
        f"{chr(10).join(items)}</section>"
    )


def json_dump_pretty(v: Any) -> str:
    """请求历史的 dict 字段美化为缩进 JSON（读起来像日志而不是一行挤一起）。"""
    import json as _json

    try:
        return _json.dumps(v, ensure_ascii=False, indent=2) if not isinstance(v, str) else v
    except Exception:  # noqa: BLE001
        return str(v)


def json_dump_cn(v: Any) -> str:
    import json as _json

    try:
        return _json.dumps(v, ensure_ascii=False)
    except Exception:  # noqa: BLE001
        return str(v)


def _cpu_timeline_chart(m: dict[str, Any]) -> str:
    """被测端 CPU 曲线（SSH 周期采样）：metrics.cpu_timeline = [{sec, cpu}]。

    与 RPS 时序图同款视觉；无数据（没配 SSH/采样失败/历史记录）诚实跳过。
    """
    pts = m.get("cpu_timeline") or []
    if not pts:
        return ""
    width, height, pad = 720, 160, 28
    n = len(pts)
    max_cpu = max(100.0, max((p.get("cpu") or 0) for p in pts))
    step = (width - pad * 2) / max(n - 1, 1)
    def _x(i: int) -> float:
        return pad + i * step
    def _y(v: float) -> float:
        return height - pad - (v / max_cpu) * (height - pad * 2)
    poly_pts = " ".join(f"{_x(i):.1f},{_y(p.get('cpu') or 0):.1f}" for i, p in enumerate(pts))
    # 60% 建议线（虚线）：被测端 CPU 常用告警水位
    return (
        f"<section class='pf-chart'><h3>被测端 CPU（SSH 周期采样，{n} 点）</h3>"
        f"<svg viewBox='0 0 {width} {height}' role='img' aria-label='CPU timeline'>"
        f"<line x1='{pad}' y1='{_y(60):.1f}' x2='{width - pad}' y2='{_y(60):.1f}' "
        f"stroke='#e5a13d' stroke-dasharray='4 3' stroke-width='1'/>"
        f"<text x='{width - pad - 64}' y='{_y(60) - 4:.1f}' font-size='10' fill='#e5a13d'>60% 水位</text>"
        f"<polyline fill='none' stroke='#3b82f6' stroke-width='1.5' points='{poly_pts}'/>"
        f"<line x1='{pad}' y1='{height - pad}' x2='{width - pad}' y2='{height - pad}' "
        f"stroke='#d8dde3' stroke-width='1'/>"
        f"<text x='{pad}' y='{height - 8}' font-size='10' fill='#9aa4b2'>0s</text>"
        f"<text x='{width - pad - 40}' y='{height - 8}' font-size='10' fill='#9aa4b2'>"
        f"{pts[-1].get('sec', 0)}s</text>"
        f"</svg></section>"
    )


def _top_errors_table(m: dict[str, Any]) -> str:
    """高频错误榜：断言失败/连接失败的消息摘要（summarize 聚的 top_errors）。

    只在 metrics 带非空 `top_errors` 时才画——历史记录/未启用断言的压测没有这块，
    诚实跳过（与 per_api 同口径）。错误率为 0 时没有失败样本，自然也是空表不画。
    """
    rows = m.get("top_errors") or []
    if not rows:
        return ""
    total = sum(int(r.get("count", 0) or 0) for r in rows)
    trs: list[str] = []
    for r in rows:
        cnt = int(r.get("count", 0) or 0)
        share = cnt / total * 100 if total else 0
        trs.append(
            "<tr>"
            f"<td class='err'>{escape(str(r.get('msg', '')))}</td>"
            f"<td class='num'>{_num(cnt, 0)}</td>"
            f"<td class='num'>{_num(share)}%</td>"
            "</tr>"
        )
    return (
        "<section class='pf-table'><h3>高频错误</h3>"
        "<table><thead><tr>"
        "<th>错误（截前 5 类）</th><th class='num'>次数</th><th class='num'>占失败比</th>"
        f"</tr></thead><tbody>{''.join(trs)}</tbody></table></section>"
    )


def _error_samples_table(m: dict[str, Any]) -> str:
    """错误样本表（对标错误钻取的"错在哪"）：前 N 条失败请求的报文细节。

    只有 metrics 带非空 `error_samples` 才画（历史记录/断言全过的压测没有这块）。
    body 已在采集侧截断到 300 字符，这里再防一道 XSS（escape）。
    """
    rows = m.get("error_samples") or []
    if not rows:
        return ""
    trs: list[str] = []
    for r in rows:
        sc = r.get("status_code")
        trs.append(
            "<tr>"
            f"<td>{escape(str(r.get('msg', '')))}</td>"
            f"<td>{escape(_short_api_name(str(r.get('name', ''))))}</td>"
            f"<td class='num'>{sc if sc is not None else '—'}</td>"
            f"<td class='mono'>{escape(str(r.get('body', '')))}</td>"
            "</tr>"
        )
    return (
        "<section class='pf-table'><h3>错误样本（前 20 条）</h3>"
        "<table><thead><tr>"
        "<th>错误</th><th>接口</th><th class='num'>状态码</th><th>响应体片段</th>"
        f"</tr></thead><tbody>{''.join(trs)}</tbody></table></section>"
    )


def render_perf_document(
    *,
    result_id: int,
    name: str,
    metrics: dict[str, Any],
    meta: dict[str, Any] | None = None,
) -> str:
    """把一次压测的 metrics 渲染成一整页自包含 HTML（汇总卡片 + 时序图）。"""
    m = metrics or {}
    safe_name = str(name or "性能压测")
    title = f"性能压测 · {safe_name}"
    err_rate = m.get("error_rate") or 0
    # 抬头右侧大数：错误率优先展示（一眼看健康度），错误率 0 时展示 TPS
    if err_rate and float(err_rate) > 0:
        hero_val, hero_lbl = f"{_num(err_rate)}%", "错误率"
    else:
        hero_val, hero_lbl = _num(m.get("tps")), "req/s"

    return (
        "<!doctype html><html lang='zh-CN'><head><meta charset='utf-8'>"
        "<meta name='viewport' content='width=device-width,initial-scale=1'>"
        f"<title>{escape(title)}</title>"
        f"<style>{_PERF_CSS}</style></head><body>"
        "<main class='pf'>"
        "<header class='pf-hero'><div class='pf-hero-info'>"
        "<div class='pf-kicker'>PRISM 性能报告</div>"
        f"<h1>{escape(title)}</h1>{_meta_line(m, meta)}"
        "</div><div class='pf-hero-stat'>"
        f"<b>{escape(hero_val)}</b><span>{escape(hero_lbl)}</span>"
        "</div></header>"
        f"{_banners(m)}"
        f"{_cards(m)}"
        f"{_charts(m)}"
        f"{_distribution_charts(m)}"
        f"{_cpu_timeline_chart(m)}"
        f"{_request_samples_section(m)}"
        f"{_per_api_table(m)}"
        f"{_top_errors_table(m)}"
        f"{_error_samples_table(m)}"
        "<p class='pf-foot'>本报告由 Prism 平台按压测结果生成 · 自包含单文件，可下载、可转发</p>"
        "</main></body></html>"
    )


def build_perf_report(
    result_id: int,
    name: str,
    metrics: dict[str, Any],
    meta: dict[str, Any] | None = None,
) -> str:
    """把一次压测结果画成 HTML 报告，落盘并返回可访问 URL（随时可重画）。"""
    path = perf_report_path(result_id)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    html = render_perf_document(result_id=result_id, name=name, metrics=metrics, meta=meta)
    with open(path, "w", encoding="utf-8") as f:
        f.write(html)
    return perf_report_url(result_id)


# ---- 外壳样式（pf- 前缀，与 native_report 的 rpt- 分开）--------------------
_PERF_CSS = (
    "*{box-sizing:border-box}"
    "body{font:14px/1.6 system-ui,'Segoe UI',sans-serif;background:#eef1f7;color:#20242b;"
    "margin:0;padding:24px}"
    ".pf{max-width:1100px;margin:0 auto}"
    # hero（与 native_report 同款渐变，视觉统一）
    ".pf-hero{display:flex;gap:24px;align-items:center;justify-content:space-between;"
    "background:linear-gradient(135deg,#243b6b 0%,#37589f 100%);color:#fff;"
    "border-radius:14px;padding:22px 28px;box-shadow:0 12px 30px #1b294d33}"
    ".pf-hero-info{min-width:0}"
    ".pf-kicker{font-size:12px;letter-spacing:2px;color:#b9c6ef;margin:0 0 4px}"
    ".pf-hero h1{margin:0 0 10px;font-size:22px;font-weight:650;line-height:1.3;word-break:break-all}"
    ".pf-meta{color:#d3ddf6;font-size:13px}"
    ".pf-meta span{display:inline-block;margin:0 16px 2px 0}"
    ".pf-meta b{color:#fff;font-weight:600}"
    ".pf-hero-stat{flex:0 0 auto;text-align:center;padding-left:16px}"
    ".pf-hero-stat b{display:block;font-size:30px;font-weight:750;line-height:1;"
    "font-variant-numeric:tabular-nums}"
    ".pf-hero-stat span{font-size:12px;color:#c6d2f2}"
    # 告警横幅（与 native_report .rpt-banner 同配色）
    ".pf-banner{background:#fff8e6;border:1px solid #f0d79a;border-left:5px solid #d99b2b;"
    "border-radius:10px;padding:12px 16px;margin:18px 0 0;color:#6b4a10;line-height:1.7}"
    ".pf-banner b{color:#8a5a05}"
    # 汇总卡片
    ".pf-cards{display:grid;grid-template-columns:repeat(auto-fit,minmax(150px,1fr));"
    "gap:14px;margin:18px 0}"
    ".pf-card{background:#fff;border:1px solid #e3e7ef;border-radius:12px;padding:15px 18px;"
    "box-shadow:0 2px 8px #17203310}"
    ".pf-card .k{font-size:12px;color:#6b7686;letter-spacing:.4px}"
    ".pf-card .v{font-size:23px;font-weight:700;margin-top:6px;color:#20242b;"
    "font-variant-numeric:tabular-nums;word-break:break-all}"
    ".pf-card .u{font-size:13px;color:#8a95a8;font-weight:500;margin-left:5px}"
    # 时序图卡片
    ".pf-chart{background:#fff;border:1px solid #e3e7ef;border-radius:12px;padding:16px 20px;"
    "margin:14px 0;box-shadow:0 2px 8px #17203310}"
    ".pf-chart h3{margin:0;font-size:15px;font-weight:650;color:#20242b}"
    ".pf-chart .sub{color:#8a95a8;font-size:12px;margin:2px 0 12px}"
    ".pf-chart svg{width:100%;height:auto;display:block}"
    # 逐接口明细表
    ".pf-table{background:#fff;border:1px solid #e3e7ef;border-radius:12px;padding:16px 20px;"
    "margin:14px 0;box-shadow:0 2px 8px #17203310;overflow-x:auto}"
    ".pf-table h3{margin:0 0 12px;font-size:15px;font-weight:650;color:#20242b}"
    ".pf-table table{width:100%;border-collapse:collapse;font-size:13px}"
    ".pf-table th,.pf-table td{padding:8px 10px;border-bottom:1px solid #eef1f7;text-align:left}"
    ".pf-table th{color:#6b7686;font-weight:600;font-size:12px;letter-spacing:.3px}"
    ".pf-table td{color:#20242b;font-variant-numeric:tabular-nums;word-break:break-all}"
    ".pf-table .num{text-align:right}"
    ".pf-table td.err{color:#e5484d;font-weight:600}"
    # 错误样本的响应体片段：等宽小字 + 灰底，读起来像日志而不是表格文本
    ".pf-table td.mono{font-family:ui-monospace,Consolas,monospace;font-size:11px;"
    "color:#5b6472;background:#f6f7f9;max-width:420px}"
    # 请求历史的报文块：等宽可换行 + 高度上限内滚动，完整内容都在（截断只在采集侧）
    "pre.rs-pre{font-family:ui-monospace,Consolas,monospace;font-size:11px;color:#3d4550;"
    "background:#f6f7f9;border-radius:4px;padding:6px 8px;margin:4px 0 0;"
    "white-space:pre-wrap;word-break:break-all;max-height:220px;overflow-y:auto}"
    ".pf-foot{color:#9aa4b2;font-size:12px;text-align:center;margin:22px 0 0}"
)
