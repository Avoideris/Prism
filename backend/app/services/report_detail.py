"""测试报告里的**用例明细**渲染器（§3.14）：步骤、请求/响应、断言、提取变量、截图。

为什么单独一个模块：这段 HTML 有两个消费者，必须长得一模一样——
1. `pytest_driver` 把它当 pytest-xhtml 的 html 附件塞进真报告（展开行里那块 `.extraHTML`）；
2. `services/html_report` 把它嵌进平台自绘的兜底页（并发/降级路径）。
写成两份必然漂：一边有断言表另一边还是光板，用户会以为平台丢数据。

**样式为什么内联在片段里**：这段 HTML 要塞进别人的报告页，既不能依赖对方的 CSS
（对方改版就散架），也不能污染对方的 CSS（类名一律 `atpd-` 前缀）。pytest-xhtml
每条用例的附件是独立注入的，没有"全局插一次样式"的位置，所以 `<style>` 跟着每个
片段走——同名规则重复出现对浏览器是幂等的，为此多出的字节比接一套 --css 文件划算。

**截图为什么分两种写法**：真报告是 `--self-contained-html` 单文件，插件只认
`data:image/png;base64,...`（`selfcontained_report._media_content` 会先 b64 校验，
喂路径它只警告一声然后原样输出，报告一挪机器就全是破图）；兜底页是平台自己服务的，
直接用 `/uploads/...` URL 更轻。

**敏感请求头一律打码**（业务定夺）：报告是会被下载、转发、贴进群里的单文件，
Authorization / Cookie 明文躺在里面等于把令牌散出去。平台自己的「执行结果」弹窗
（要登录才看得到）保持明文不动，两边是刻意的不同口径。
"""
from __future__ import annotations

import base64
import json
import os
from html import escape
from typing import Any

# ---- 闸门 ----------------------------------------------------------------
# 单个文本字段（请求体/响应体/断言值）截断阈值。报告不是数据库，超了就指回弹窗。
MAX_TEXT_CHARS = 4000
# 单张截图内嵌上限。base64 把体积放大 4/3，所以 6MB 的 PNG 进报告约 8MB。
# 取 6MB 是量出来的：第一次真跑一条现成的 UI 用例（m.baidu.com 整页截图）就出了
# **2,151,717 字节 = 2.05MB**，刚好被原来的 2MB 卡掉、退化成一条链接——整页截图
# 长页面动辄 2MB 以上，2MB 等于「常规截图基本都看不到图」，那报告里的截图就白做了。
# 抬这个数**不改变最坏情况**：一份报告的内嵌总量由下面的单用例 20MB 预算封死，
# 单张上限只决定「一张巨图是整张进去还是退成链接」。
MAX_IMAGE_BYTES = 6 * 1024 * 1024
# 单条用例所有截图的内嵌总量上限（一条 UI 用例可能截十几张）。
MAX_CASE_IMAGE_BYTES = 20 * 1024 * 1024

# ---- 敏感请求头 ----------------------------------------------------------
# 按 header 名的**子串**匹配（大小写无关）：真实请求头五花八门
# （X-Api-Key / x-auth-token / Proxy-Authorization / Set-Cookie…），
# 精确列表一定漏，宁可多打码几个不影响排查的头。
_SENSITIVE_HINTS = (
    "authorization",
    "cookie",
    "token",
    "secret",
    "password",
    "passwd",
    "api-key",
    "apikey",
    "api_key",
    "credential",
    "signature",
    "session",
    "auth",
)
# 打码时保留的认证方案前缀：`Bearer` / `Basic` 本身不是秘密，却是排查时最想先看到的
# 一眼信息（"到底带没带 Bearer"）。
_AUTH_SCHEMES = ("bearer", "basic", "token", "digest", "apikey")
_KEEP_HEAD = 4
_KEEP_TAIL = 4
# 短于这个长度的秘密整条打星：留前 4 后 4 等于把一个 10 位的令牌泄露 8 位。
_MIN_MASKABLE = 12


def is_sensitive_header(name: str) -> bool:
    """这个请求头名是否该打码。"""
    lowered = str(name or "").lower()
    return any(hint in lowered for hint in _SENSITIVE_HINTS)


def mask_secret(value: Any) -> str:
    """把一个秘密值打码成 `前 4 位****后 4 位`，认证方案前缀原样保留。"""
    text = "" if value is None else str(value)
    if not text.strip():
        return text
    head, sep, rest = text.partition(" ")
    if sep and head.lower() in _AUTH_SCHEMES:
        return f"{head} {_mask_core(rest)}"
    return _mask_core(text)


def _mask_core(text: str) -> str:
    body = text.strip()
    if len(body) <= _MIN_MASKABLE:
        return "****"
    return f"{body[:_KEEP_HEAD]}****{body[-_KEEP_TAIL:]}"


# ---- 通用小工具 ----------------------------------------------------------
_BADGES = {
    "passed": "通过",
    "failed": "失败",
    "error": "错误",
    "skipped": "跳过",
    "warn": "告警",
    "ok": "通过",
}

# 提取来源的中文名（§5.35）。键必须与 runner/api_runner.py::EXTRACT_SOURCES 一致——
# 刻意不 import 那个常量（报告渲染不该把执行器连 httpx 一起拖进来），改用
# tests/test_extractors.py 里的一条断言钉住两边不漂。
_SOURCE_LABELS = {
    "body": "响应体",
    "raw": "响应原文",
    "regex": "正则",
    "header": "响应头",
    "cookie": "Cookie",
    "status": "状态码",
    "elapsed": "响应耗时",
}


def _badge(status: Any) -> str:
    s = str(status or "unknown")
    return f"<span class='atpd-b atpd-{escape(s)}'>{escape(_BADGES.get(s, s))}</span>"


def _stringify(value: Any) -> str:
    """把任意值渲染成人能读的文本（dict/list 走带缩进的 JSON，且不转义中文）。"""
    if value is None:
        return ""
    if isinstance(value, str):
        return value
    if isinstance(value, (dict, list, tuple)):
        try:
            return json.dumps(value, ensure_ascii=False, indent=2)
        except (TypeError, ValueError):
            return str(value)
    return str(value)


def _pre(value: Any) -> str:
    """长文本块：转义 + 超长截断，并写明去哪看全的。"""
    text = _stringify(value)
    if not text:
        return "<span class='atpd-empty'>（空）</span>"
    clipped = len(text) > MAX_TEXT_CHARS
    if clipped:
        text = text[:MAX_TEXT_CHARS]
    tail = (
        "<div class='atpd-note'>…内容过长已截断，完整内容见平台「执行结果」弹窗</div>"
        if clipped
        else ""
    )
    return f"<pre class='atpd-pre'>{escape(text)}</pre>{tail}"


# 请求体的发送方式（app.core.body 的 kind），报告里标出来：表单体渲染成 dict 之后
# 光看内容分不出走的是 data= 还是 json=。老记录没有这个字段 → 退回不带后缀的「请求体」。
_BODY_KIND_LABEL = {"json": "JSON", "data": "表单", "content": "原文"}


def _body_label(req: Any) -> str:
    kind = req.get("body_kind") if isinstance(req, dict) else None
    label = _BODY_KIND_LABEL.get(str(kind or ""))
    return f"请求体（{label}）" if label else "请求体"


def _kv_table(mapping: Any, *, mask: bool = False) -> str:
    """键值表。``mask=True`` 时按键名判敏感并打码（请求/响应头、提取的变量）。"""
    if not isinstance(mapping, dict) or not mapping:
        return "<span class='atpd-empty'>（空）</span>"
    rows = []
    for key, value in mapping.items():
        shown = mask_secret(value) if (mask and is_sensitive_header(key)) else _stringify(value)
        flag = " <span class='atpd-masked'>已打码</span>" if (mask and is_sensitive_header(key)) else ""
        if len(shown) > MAX_TEXT_CHARS:
            shown = shown[:MAX_TEXT_CHARS] + " …（已截断）"
        rows.append(
            f"<tr><th>{escape(str(key))}{flag}</th><td>{escape(shown)}</td></tr>"
        )
    return f"<table class='atpd-kv'>{''.join(rows)}</table>"


def _section(title: str, body: str, *, open_: bool = False) -> str:
    """一段可折叠详情。用原生 `<details>`：报告页里我们没法带自己的 JS。"""
    return (
        f"<details class='atpd-sec'{' open' if open_ else ''}>"
        f"<summary>{escape(title)}</summary><div class='atpd-secbody'>{body}</div></details>"
    )


# ---- 接口夹具（§5.39）----------------------------------------------------
# 键与中文名对齐 runner/fixtures.py::_rec 写进记录里的取值。夹具是**隐式生效**的：
# 报告里不列出来的话，现场只看到"变量莫名有值/莫名没值"，没有任何线索指回那条夹具。
_FIXTURE_SCOPES = {"session": "会话级", "case": "用例级"}
_FIXTURE_PHASES = {"setup": "前置", "teardown": "后置"}
_FIXTURE_KINDS = {"api": "接口", "script": "脚本", "sql": "清理 SQL", "none": "无"}

# 会话级夹具面板的幂等标记。pytest-xhtml 的报告是**事后补**的（会话档 teardown 跑在
# pytest 写完报告之后，见 `pytest_driver.run_session` 的 finally），补两次就会有两份面板。
# 口径与 `SHOT_VIEWER_MARKER` 一致：标记写在自己那层元素的属性上，认标记就跳过。
SESSION_FIXTURE_ATTR = ' data-atpd="session-fixtures"'
SESSION_FIXTURE_MARKER = SESSION_FIXTURE_ATTR.strip()


def _fixture_table(records: Any) -> str:
    """夹具执行记录表。状态色板直接复用 `_BADGES` / `.atpd-b`，不另认一套状态词。"""
    rows = []
    for r in records:
        if not isinstance(r, dict):
            continue
        status = str(r.get("status") or "unknown")
        message = _stringify(r.get("message"))
        if len(message) > MAX_TEXT_CHARS:
            message = message[:MAX_TEXT_CHARS] + " …（已截断）"
        rows.append(
            "<tr>"
            f"<td>{escape(_stringify(r.get('name')))}</td>"
            f"<td>{escape(_FIXTURE_SCOPES.get(str(r.get('scope')), str(r.get('scope') or '')))}</td>"
            f"<td>{escape(_FIXTURE_PHASES.get(str(r.get('phase')), str(r.get('phase') or '')))}</td>"
            f"<td>{escape(_FIXTURE_KINDS.get(str(r.get('kind')), str(r.get('kind') or '')))}</td>"
            f"<td><span class='atpd-b atpd-{escape(status)}'>"
            f"{escape(_BADGES.get(status, status))}</span></td>"
            f"<td class='atpd-m'>{int(r.get('duration_ms') or 0)} ms</td>"
            f"<td>{escape(message)}</td>"
            "</tr>"
        )
    if not rows:
        return "<span class='atpd-empty'>（空）</span>"
    return (
        "<table class='atpd-as'><thead><tr><th>夹具</th><th>作用域</th><th>阶段</th>"
        f"<th>类型</th><th>状态</th><th>耗时</th><th>说明</th></tr></thead>"
        f"<tbody>{''.join(rows)}</tbody></table>"
    )


def _fixture_summary(records: list) -> tuple[str, bool]:
    """夹具段的标题与「是否默认展开」。全 ok 就折起来，有一条不 ok 就摊开。"""
    bad = [r for r in records if isinstance(r, dict) and r.get("status") not in ("ok", None)]
    if bad:
        return f"接口夹具（{len(records)} 条，{len(bad)} 条未通过）", True
    return f"接口夹具（{len(records)} 条）", False


def render_session_fixtures(records: Any, *, with_style: bool = True) -> str:
    """会话级夹具面板：**整次执行一份**，挂在报告顶部，不挂在用例下面。

    位置是产品语义的一部分。会话档夹具的卖点就是"只跑一次"（§5.39），把它复制到每条
    用例下面会让人以为每条用例都跑了一遍——那正是这个功能要区分的东西。用例档的仍旧
    挂在各自用例下（`render_case_detail` 里那段），两处渲染共用 `_fixture_table`。

    没有记录时返回空串：报告里多一个空面板等于告诉人"这次有夹具但什么都没干"。

    :param with_style: 进 pytest-xhtml 报告要带一份 `DETAIL_CSS`（那页是第三方模板，
        没有 atpd-* 样式）；进平台自绘兜底页传 False（整页的 `<style>` 已经带了）。
    """
    rows = [r for r in (records or []) if isinstance(r, dict)]
    if not rows:
        return ""
    title, open_ = _fixture_summary(rows)
    style = f"<style>{DETAIL_CSS}</style>" if with_style else ""
    return (
        f"<div class='atpd atpd-sfx'{SESSION_FIXTURE_ATTR}>{style}"
        f"{_section('会话级 · ' + title, _fixture_table(rows), open_=open_)}</div>"
    )


# ---- 截图 ----------------------------------------------------------------
def resolve_screenshots(res: dict[str, Any]) -> list[dict[str, Any]]:
    """收齐这条用例的截图，并**就地判定**每张能不能内嵌。

    返回项：``{step_index, step_name, name, url, b64, skip_reason}``。
    ``b64`` 有值＝可内嵌；``skip_reason`` 有值＝超限/读不到，退化成一条链接。
    读不到文件不抛异常：报告缺一张图是小事，把一次执行的报告整份弄没是大事。
    """
    shots: list[dict[str, Any]] = []
    budget = MAX_CASE_IMAGE_BYTES
    for idx, step in enumerate(res.get("steps") or [], start=1):
        if not isinstance(step, dict):
            continue
        for art in step.get("artifacts") or []:
            if not isinstance(art, dict) or art.get("type") != "screenshot":
                continue
            item = {
                "step_index": idx,
                "step_name": str(step.get("name") or f"步骤 {idx}"),
                "name": str(art.get("name") or f"screenshot-{idx}.png"),
                "url": str(art.get("url") or ""),
                "b64": None,
                "skip_reason": None,
            }
            path = art.get("path")
            try:
                size = os.path.getsize(path) if path else 0
            except OSError:
                item["skip_reason"] = "截图文件已不在磁盘上"
                shots.append(item)
                continue
            if size > MAX_IMAGE_BYTES:
                item["skip_reason"] = f"单张超过 {MAX_IMAGE_BYTES // 1024 // 1024}MB 上限"
            elif size > budget:
                item["skip_reason"] = f"本用例内嵌截图已达 {MAX_CASE_IMAGE_BYTES // 1024 // 1024}MB 上限"
            else:
                try:
                    with open(path, "rb") as f:
                        item["b64"] = base64.b64encode(f.read()).decode("ascii")
                    budget -= size
                except OSError:
                    item["skip_reason"] = "截图文件读取失败"
            shots.append(item)
    return shots


def _shot_cell(shots: list[dict[str, Any]], step_index: int, mode: str) -> str:
    """步骤行里的截图格：真报告指向下方媒体区，兜底页直接放缩略图。"""
    mine = [s for s in shots if s["step_index"] == step_index]
    if not mine:
        return ""
    parts = []
    for shot in mine:
        link = (
            f"<a href='{escape(shot['url'])}' target='_blank'>{escape(shot['name'])}</a>"
            if shot["url"]
            else escape(shot["name"])
        )
        if shot["skip_reason"]:
            parts.append(f"<div class='atpd-note'>{link}（未内嵌：{escape(shot['skip_reason'])}）</div>")
        elif mode == "builtin":
            parts.append(
                f"<a href='{escape(shot['url'])}' target='_blank' class='atpd-shot'>"
                f"<img src='{escape(shot['url'])}' alt='{escape(shot['name'])}'></a>"
            )
        else:
            parts.append(f"<div class='atpd-note'>📷 {link}（见下方截图区）</div>")
    return "".join(parts)


# ---- 主渲染 --------------------------------------------------------------
def _api_step_rows(res: dict[str, Any], shots: list[dict[str, Any]], mode: str) -> str:
    rows = []
    for idx, step in enumerate(res.get("steps") or [], start=1):
        if not isinstance(step, dict):
            continue
        req = step.get("request") if isinstance(step.get("request"), dict) else {}
        resp = step.get("response") if isinstance(step.get("response"), dict) else {}
        rows.append(
            "<tr class='atpd-row'>"
            f"<td>{idx}</td>"
            f"<td>{escape(str(step.get('name') or ''))}</td>"
            f"<td class='atpd-m'>{escape(str(req.get('method') or ''))}</td>"
            f"<td class='atpd-url'>{escape(str(req.get('url') or ''))}</td>"
            f"<td>{escape(str(resp.get('status_code') or ''))}</td>"
            f"<td>{int(step.get('duration_ms') or 0)} ms</td>"
            f"<td>{_badge(step.get('status'))}</td></tr>"
        )
        detail = (
            _section(
                "请求",
                "<table class='atpd-kv'>"
                f"<tr><th>请求头</th><td>{_kv_table(req.get('headers'), mask=True)}</td></tr>"
                f"<tr><th>Query 参数</th><td>{_kv_table(req.get('params'))}</td></tr>"
                f"<tr><th>{_body_label(req)}</th><td>{_pre(req.get('body'))}</td></tr></table>",
            )
            + _section(
                "响应",
                "<table class='atpd-kv'>"
                f"<tr><th>状态码</th><td>{escape(str(resp.get('status_code') or ''))}</td></tr>"
                f"<tr><th>响应头</th><td>{_kv_table(resp.get('headers'), mask=True)}</td></tr>"
                f"<tr><th>响应体</th><td>{_pre(resp.get('body'))}</td></tr></table>",
            )
            + _assert_section(step.get("assertions"))
            + _extract_section(step.get("extractions"))
            + _step_error(step.get("error"))
            + _shot_cell(shots, idx, mode)
        )
        rows.append(f"<tr class='atpd-det'><td colspan='7'>{detail}</td></tr>")
    return "".join(rows)


def _ui_step_rows(res: dict[str, Any], shots: list[dict[str, Any]], mode: str) -> str:
    rows = []
    for idx, step in enumerate(res.get("steps") or [], start=1):
        if not isinstance(step, dict):
            continue
        rows.append(
            "<tr class='atpd-row'>"
            f"<td>{idx}</td>"
            f"<td>{escape(str(step.get('name') or ''))}</td>"
            f"<td class='atpd-m'>{escape(str(step.get('action') or ''))}</td>"
            f"<td class='atpd-url'>{escape(str(step.get('locator') or ''))}</td>"
            f"<td>{escape(str(step.get('value') or ''))}</td>"
            f"<td>{int(step.get('duration_ms') or 0)} ms</td>"
            f"<td>{_badge(step.get('status'))}</td></tr>"
        )
        detail = (
            _assert_section(step.get("assertions"))
            + _step_error(step.get("error"))
            + _shot_cell(shots, idx, mode)
        )
        if detail:
            rows.append(f"<tr class='atpd-det'><td colspan='7'>{detail}</td></tr>")
    return "".join(rows)


def _assert_section(assertions: Any) -> str:
    if not isinstance(assertions, list) or not assertions:
        return ""
    rows = []
    passed = 0
    for a in assertions:
        if not isinstance(a, dict):
            continue
        if a.get("status") == "passed":
            passed += 1
        rows.append(
            "<tr>"
            f"<td>{escape(str(a.get('type') or ''))}</td>"
            f"<td>{escape(_clip(_stringify(a.get('expected'))))}</td>"
            f"<td>{escape(_clip(_stringify(a.get('actual'))))}</td>"
            f"<td>{_badge(a.get('status'))}</td>"
            f"<td>{escape(_clip(_stringify(a.get('error'))))}</td></tr>"
        )
    table = (
        "<table class='atpd-as'><thead><tr>"
        "<th>类型</th><th>期望</th><th>实际</th><th>结果</th><th>说明</th>"
        f"</tr></thead><tbody>{''.join(rows)}</tbody></table>"
    )
    # 断言默认展开：这是失败时第一眼要看的东西，不该还要多点一下
    return _section(f"断言（{passed}/{len(rows)} 通过）", table, open_=passed != len(rows))


def _extract_section(extractions: Any) -> str:
    """变量提取明细（§5.35）：逐条列出来源 / 表达式 / 取到的值。

    未命中的也列——只列命中的话，配错表达式的症状会推迟到后续步骤的
    「${token} 未命中」上，那句话说的是"变量没定义"，真因却是"提取没匹配上"。
    值按**变量名**判敏感并打码，判据与请求头那边同一个 `is_sensitive_header`：
    登录取 token 存变量再往下传是最常见的一段，请求头打了码而这里原样列出来
    等于那道码没打。
    """
    if not isinstance(extractions, list) or not extractions:
        return ""
    rows = []
    ok_count = 0
    for item in extractions:
        if not isinstance(item, dict):
            continue
        name = str(item.get("name") or "")
        ok = bool(item.get("ok"))
        if ok:
            ok_count += 1
            masked = is_sensitive_header(name)
            shown = mask_secret(item.get("value")) if masked else _stringify(item.get("value"))
            value_cell = escape(_clip(shown)) + (
                " <span class='atpd-masked'>已打码</span>" if masked else ""
            )
        else:
            value_cell = f"<span class='atpd-err'>{escape(_clip(_stringify(item.get('error'))))}</span>"
        rows.append(
            "<tr>"
            f"<td>{escape(name)}</td>"
            f"<td>{escape(_SOURCE_LABELS.get(str(item.get('source') or 'body'), str(item.get('source'))))}</td>"
            f"<td>{escape(_clip(str(item.get('expr') or '')))}</td>"
            f"<td>{_badge('passed' if ok else 'failed')}</td>"
            f"<td>{value_cell}</td></tr>"
        )
    if not rows:
        return ""
    table = (
        "<table class='atpd-as'><thead><tr>"
        "<th>变量名</th><th>来源</th><th>表达式</th><th>结果</th><th>值 / 原因</th>"
        f"</tr></thead><tbody>{''.join(rows)}</tbody></table>"
    )
    # 有未命中就默认展开：那正是"下一步为什么拿不到变量"的答案
    return _section(f"变量提取（{ok_count}/{len(rows)} 命中）", table, open_=ok_count != len(rows))


def _step_error(error: Any) -> str:
    text = _stringify(error)
    if not text:
        return ""
    return f"<div class='atpd-err'>{escape(_clip(text))}</div>"


def _clip(text: str) -> str:
    return text if len(text) <= MAX_TEXT_CHARS else text[:MAX_TEXT_CHARS] + " …（已截断）"


def render_case_detail(
    res: dict[str, Any],
    *,
    mode: str = "pytest",
    shots: list[dict[str, Any]] | None = None,
    with_style: bool = True,
) -> str:
    """把一条用例的执行结果渲染成明细 HTML 片段。

    :param mode: ``pytest``＝进真报告（截图另走图片附件，这里只留指路）；
        ``builtin``＝进平台自绘兜底页（截图直接内嵌 URL 缩略图）。
    :param shots: `resolve_screenshots` 的结果；不给则就地算一遍。
    :param with_style: 是否带上 `<style>`。兜底页整页只需要一份，故传 False。
    """
    if shots is None:
        shots = resolve_screenshots(res)
    case_type = str(res.get("case_type") or "api")
    is_ui = case_type == "ui"
    head = (
        "<tr><th>#</th><th>步骤</th><th>动作</th><th>元素定位</th><th>输入值</th><th>耗时</th><th>结果</th></tr>"
        if is_ui
        else "<tr><th>#</th><th>步骤</th><th>方法</th><th>URL</th><th>状态码</th><th>耗时</th><th>结果</th></tr>"
    )
    rows = _ui_step_rows(res, shots, mode) if is_ui else _api_step_rows(res, shots, mode)
    body = (
        f"<table class='atpd-st'><thead>{head}</thead><tbody>{rows}</tbody></table>"
        if rows
        else "<div class='atpd-empty'>本次执行没有步骤明细（用例可能在启动阶段就失败或被跳过）</div>"
    )

    extracted = res.get("extracted")
    if isinstance(extracted, dict) and extracted:
        # 提取的变量同样按键名打码：登录取 token 存进变量再往下传是接口测试里最常见的
        # 一段，请求头那边把 Authorization 打了码、这边却把同一个令牌原样列出来，等于
        # 前面那道码没打。判据用的是同一个 is_sensitive_header，两处不会各自漂。
        body += _section("提取的变量", _kv_table(extracted, mask=True), open_=True)

    teardown = res.get("teardown")
    if isinstance(teardown, dict) and teardown.get("status") not in (None, "skipped"):
        body += _section(
            f"后置处理（{_BADGES.get(str(teardown.get('status')), str(teardown.get('status')))}）",
            _kv_table(teardown),
        )

    fixtures = res.get("fixtures")
    if isinstance(fixtures, list) and fixtures:
        # 用例档夹具（§5.39）：跑在这条用例自己的前后，所以挂在这条用例下面。
        # 会话档的记录落不进任何一条 res，走 `render_session_fixtures` 挂在报告顶部
        # （§5.43；原先只进 notes，报告里于是一个字都看不到）。
        title, open_ = _fixture_summary(fixtures)
        body += _section(title, _fixture_table(fixtures), open_=open_)

    # 用例级前置被跳过（§5.52）：未知语言 / 未装 quickjs。用例状态照旧 passed，所以
    # 只看状态徽章的人不会发现"脚本写在那儿但一行没跑"——这条提示是它唯一的可见通道。
    # 挂在步骤表**之前**：前置跑在用例本体之前，位置跟着时序走。
    pre_skipped = _stringify(res.get("pre_skipped"))
    if pre_skipped:
        body = (
            f"<div class='atpd-note'>前置脚本被跳过：{escape(_clip(pre_skipped))}</div>"
        ) + body

    case_err = _stringify(res.get("error"))
    if case_err:
        body = f"<div class='atpd-err'>{escape(_clip(case_err))}</div>" + body

    style = f"<style>{DETAIL_CSS}</style>" if with_style else ""
    return f"<div class='atpd'>{style}{body}</div>"


def build_pytest_extras(res: dict[str, Any]) -> list[dict[str, Any]]:
    """造 pytest-xhtml 的附件列表：一段明细 HTML + 每张可内嵌截图一个图片附件。

    刻意**不 import pytest_xhtml**：它的 extras 就是一批普通 dict（见
    `pytest_xhtml/extras.py`），自己拼等价字典即可，于是本模块在没装插件的环境
    （平台自身单测）里也能直接测。

    只用 html / image 两种格式是有原因的：报告页的 `app.js` 只渲染
    image / video / html 三类，`text` / `json` / `url` 附件**会被静默丢掉**——
    超限截图因此走片段里的 `<a>`，不走 `extras.url`。
    """
    shots = resolve_screenshots(res)
    out: list[dict[str, Any]] = [
        {
            "name": None,
            "format_type": "html",
            "content": render_case_detail(res, mode="pytest", shots=shots),
            "mime_type": None,
            "extension": None,
        }
    ]
    for shot in shots:
        if not shot["b64"]:
            continue
        # 附件名要能一眼对上步骤表里的第几步。UI 步骤名**本来就带序号**
        # （见 `ui_runner._step_name` 的 `f"{idx}. …"`），无条件加前缀会渲染成
        # 「2. 2. 截图」；接口步骤名不带，所以按需补。
        label = str(shot["step_name"])
        prefix = f"{shot['step_index']}."
        if not label.startswith(prefix):
            label = f"{prefix} {label}"
        out.append(
            {
                "name": label,
                "format_type": "image",
                "content": shot["b64"],
                "mime_type": "image/png",
                "extension": "png",
            }
        )
    return out


# ---- 纯文本执行日志 ------------------------------------------------------
# 报告里那块 log 面板的上限。比 MAX_TEXT_CHARS 宽得多：一条 UI 用例几十个步骤是常态，
# 砍太狠就又回到「没有日志」那个起点了。
MAX_LOG_CHARS = 20000
# 单个值在日志里的长度上限（响应体那种几十 KB 的东西不进日志，日志要能一眼扫完）。
MAX_LOG_VALUE_CHARS = 200


def _log_status(status: Any) -> str:
    s = str(status or "unknown")
    return _BADGES.get(s, s)


def _log_value(value: Any) -> str:
    """日志里的单值：压成一行 + 截断。日志靠换行分条，值里的换行会把结构冲散。

    空值给 `（空）` 而不是空串：HTML 明细里空格有表头兜着看得懂，日志里
    `实际= → 失败` 那个悬着的等号会让人以为是渲染坏了。
    """
    text = _stringify(value).replace("\r\n", "\n").replace("\n", "\\n")
    if not text:
        return "（空）"
    if len(text) > MAX_LOG_VALUE_CHARS:
        text = text[:MAX_LOG_VALUE_CHARS] + "…"
    return text


def _log_block(text: Any, prefix: str = "      ") -> str:
    """多行文本按行缩进：日志里不许有顶格的续行，否则会被当成新条目读。"""
    lines = _stringify(text).replace("\r\n", "\n").split("\n")
    return "\n".join(prefix + line for line in lines)


def render_case_log(res: dict[str, Any]) -> str:
    """把一条用例的执行结果渲染成**纯文本**执行日志。

    去处是 pytest-xhtml 报告里那块 log 面板（`report.sections` → 插件的
    `_process_logs`）。那块面板此前永远是 "No log output captured."，因为平台的执行
    根本不经 print/logging——步骤全在自研 runner 里跑，pytest 一个字都没捕到；
    而且驱动层刻意用 `--capture=sys` + `log_level=WARNING` 把后端服务自己的 SQL 噪音
    挡在报告外，就更不会有东西掉进那块面板。所以日志得由平台自己递过去。

    与上面那套 HTML 明细是**同一批数据的两种读法**，不是两份账：明细是给点开看的
    表格，这份是给扫、给搜、给贴进工单的纯文本（失败时 pytest 还会把它打到终端）。

    提取的变量在这里**按敏感词打码**，而上面的明细表不打——不是两套规矩：这段文本
    会跟着 pytest 的失败摘要进终端与后端日志，比只躺在报告里的表格散布得远。
    """
    steps = [s for s in (res.get("steps") or []) if isinstance(s, dict)]
    is_ui = str(res.get("case_type") or "api") == "ui"
    counts = {"passed": 0, "failed": 0, "error": 0, "skipped": 0}
    for step in steps:
        status = str(step.get("status") or "")
        if status in counts:
            counts[status] += 1

    lines: list[str] = [
        f"用例「{res.get('name') or '未命名'}」#{res.get('case_id')}"
        f" · 类型 {'UI' if is_ui else 'API'}"
        f" · 结果 {_log_status(res.get('status'))}"
        f" · 耗时 {int(res.get('duration_ms') or 0)} ms",
        f"步骤 {len(steps)} 个：通过 {counts['passed']} · 失败 {counts['failed']}"
        f" · 错误 {counts['error']} · 跳过 {counts['skipped']}",
        "-" * 64,
    ]

    if not steps:
        lines.append("（没有步骤明细：用例可能在启动阶段就失败，或整条被跳过）")

    # 用例级前置被跳过（§5.52）：和 HTML 明细同一个数据源、同一个位置约定（步骤之前）。
    # 纯文本这份会跟着 pytest 失败摘要进终端与后端日志，所以更该带上它。
    pre_skipped = _stringify(res.get("pre_skipped"))
    if pre_skipped:
        lines.append(f"前置脚本被跳过：{pre_skipped}")
        lines.append("-" * 64)

    total = len(steps)
    for idx, step in enumerate(steps, start=1):
        lines.append(
            f"[{idx}/{total}] {_log_status(step.get('status'))}"
            f" · {int(step.get('duration_ms') or 0)} ms"
            f" · {step.get('name') or '(未命名步骤)'}"
        )
        if is_ui:
            target = " ".join(
                x for x in (str(step.get("action") or ""), str(step.get("locator") or "")) if x
            )
            value = step.get("value")
            if value not in (None, ""):
                target += f" = {_log_value(value)}"
            if target.strip():
                lines.append(f"      {target}")
        else:
            req = step.get("request") if isinstance(step.get("request"), dict) else {}
            resp = step.get("response") if isinstance(step.get("response"), dict) else {}
            call = " ".join(
                x for x in (str(req.get("method") or ""), str(req.get("url") or "")) if x
            )
            code = resp.get("status_code")
            if code not in (None, ""):
                call = f"{call} → {code}" if call else f"→ {code}"
            if call:
                lines.append(f"      {call}")

        for assertion in step.get("assertions") or []:
            if not isinstance(assertion, dict):
                continue
            note = assertion.get("error")
            lines.append(
                f"      断言 {assertion.get('type') or ''}"
                f" 期望={_log_value(assertion.get('expected'))}"
                f" 实际={_log_value(assertion.get('actual'))}"
                f" → {_log_status(assertion.get('status'))}"
                + (f"：{_log_value(note)}" if note else "")
            )

        for item in step.get("extractions") or []:
            if not isinstance(item, dict):
                continue
            name = str(item.get("name") or "")
            source = _SOURCE_LABELS.get(str(item.get("source") or "body"), str(item.get("source")))
            if item.get("ok"):
                value = item.get("value")
                shown = mask_secret(value) if is_sensitive_header(name) else _log_value(value)
                tail = f" → {shown}"
            else:
                # 未命中也写进日志：日志面板常常是排查"下一步变量为空"时唯一还在的东西
                tail = f" → 未命中：{_log_value(item.get('error'))}"
            lines.append(f"      提取 {name} [{source}] {item.get('expr') or ''}{tail}")

        for art in step.get("artifacts") or []:
            if isinstance(art, dict) and art.get("type") == "screenshot":
                lines.append(f"      截图 {art.get('name') or ''} {art.get('url') or ''}".rstrip())

        if step.get("error"):
            lines.append("      错误：")
            lines.append(_log_block(step["error"], "        "))

    extracted = res.get("extracted")
    if isinstance(extracted, dict) and extracted:
        pairs = []
        for key, value in extracted.items():
            shown = mask_secret(value) if is_sensitive_header(key) else _log_value(value)
            pairs.append(f"{key}={shown}")
        lines.append("-" * 64)
        lines.append("提取的变量：" + " · ".join(pairs))

    teardown = res.get("teardown")
    if isinstance(teardown, dict) and teardown.get("status") not in (None, "skipped"):
        lines.append(
            f"后置处理：{_log_status(teardown.get('status'))}"
            f" · {int(teardown.get('duration_ms') or 0)} ms"
            + (f" · {_log_value(teardown.get('message'))}" if teardown.get("message") else "")
        )

    fixtures = res.get("fixtures")
    if isinstance(fixtures, list) and fixtures:
        lines.append("-" * 64)
        lines.append("接口夹具：")
        for r in fixtures:
            if not isinstance(r, dict):
                continue
            phase = _FIXTURE_PHASES.get(str(r.get("phase")), str(r.get("phase") or ""))
            kind = _FIXTURE_KINDS.get(str(r.get("kind")), str(r.get("kind") or ""))
            lines.append(
                f"  {_stringify(r.get('name'))} [{phase}·{kind}]"
                f" {_log_status(r.get('status'))} · {int(r.get('duration_ms') or 0)} ms"
                + (f" · {_log_value(r.get('message'))}" if r.get("message") else "")
            )

    if res.get("error"):
        lines.append("-" * 64)
        lines.append("用例级错误：")
        lines.append(_log_block(res["error"], "  "))

    text = "\n".join(lines)
    if len(text) > MAX_LOG_CHARS:
        text = (
            text[:MAX_LOG_CHARS]
            + "\n…（执行日志过长已截断，完整明细见本行展开后的步骤表，或平台「执行结果」弹窗）"
        )
    return text


# ---- 报告里的截图查看器 --------------------------------------------------
# 注入标记：`patch_xhtml_report` 靠它判「这份报告已经补过了」，改标记等于让所有
# 老报告再被补一遍，所以它和下面那段 JS 是一对，别单独动。
SHOT_VIEWER_MARKER = 'data-atpd="shot-viewer"'

# 为什么平台要自带一个查看器：报告用 `--self-contained-html` 出，截图被内联成
# `data:image/png;base64,...`；而 pytest-xhtml 的点击处理是
#   const openImg = () => { window.open(mediaViewer.activeFile.path, '_blank') }
# 浏览器从 Chrome 60 / Firefox 59 起就禁止把**顶层窗口**导航到 data: URL，于是点截图
# 得到的是一个打不开的标签页（实测 window.open 直接不产生新页面）。
# 插件是第三方依赖，改 site-packages 一次 pip install 就没了，所以补在我们自己的
# 产物上：捕获阶段拦下这次点击 → 页内放大。用页内遮罩而不是 blob: 新标签，是因为
# 报告的定位就是**能下载、能转发的单文件**，file:// 打开时源是 opaque 的，
# blob: 顶层导航同样会被拦——那等于把一个坑换成另一个坑。
SHOT_VIEWER_JS = r"""
(function () {
  if (window.__atpdShotViewer) { return; }
  window.__atpdShotViewer = 1;

  var box = document.createElement('div');
  box.id = 'atpd-lightbox';
  box.style.cssText = 'position:fixed;top:0;right:0;bottom:0;left:0;z-index:99999;display:none;' +
    'flex-direction:column;align-items:center;justify-content:center;gap:10px;' +
    'background:rgba(16,18,24,.93);padding:20px;box-sizing:border-box';

  var pic = document.createElement('img');
  pic.alt = '截图原图';
  pic.style.cssText = 'max-width:96vw;max-height:82vh;object-fit:contain;background:#fff;' +
    'border-radius:6px;box-shadow:0 10px 40px rgba(0,0,0,.5)';

  var bar = document.createElement('div');
  bar.style.cssText = 'color:#e8ebf2;font:13px/1.6 system-ui,Segoe UI,sans-serif;display:flex;' +
    'align-items:center;gap:16px;flex-wrap:wrap;justify-content:center;max-width:96vw';

  var label = document.createElement('span');
  var dl = document.createElement('a');
  dl.textContent = '下载原图';
  dl.style.cssText = 'color:#8ab4ff;text-decoration:underline;cursor:pointer';
  var tip = document.createElement('span');
  tip.textContent = '点空白处或按 Esc 关闭';
  tip.style.cssText = 'color:#98a1b3';
  bar.appendChild(label);
  bar.appendChild(dl);
  bar.appendChild(tip);

  box.appendChild(pic);
  box.appendChild(bar);

  function hide() {
    box.style.display = 'none';
    pic.removeAttribute('src');
    // 固定层本身不应改变报告页面的横向滚动范围；恢复打开前的页面状态。
    document.documentElement.style.overflow = box.__atpdOverflowHtml || '';
    document.body.style.overflow = box.__atpdOverflowBody || '';
  }

  function show(src, name) {
    box.__atpdOverflowHtml = document.documentElement.style.overflow;
    box.__atpdOverflowBody = document.body.style.overflow;
    document.documentElement.style.overflow = 'hidden';
    document.body.style.overflow = 'hidden';
    pic.src = src;
    label.textContent = name || '截图';
    dl.href = src;
    // 名字来自插件的 .media__name，而那是**步骤标签**（如「1. 点击 登录按钮」），
    // 中文和空格进不了文件名，剥掉后剩个「1」正好当序号用；剥空了才退回 screenshot。
    var base = String(name || '').replace(/[^0-9A-Za-z._-]+/g, '_').replace(/^[_.]+|[_.]+$/g, '');
    if (!base) { base = 'screenshot'; }
    dl.setAttribute('download', /\.png$/i.test(base) ? base : base + '.png');
    box.style.display = 'flex';
  }

  box.addEventListener('click', function (e) {
    if (e.target !== dl) { hide(); }
  });
  document.addEventListener('keydown', function (e) {
    if (e.key === 'Escape' || e.keyCode === 27) { hide(); }
  });

  document.addEventListener('click', function (e) {
    var el = e.target;
    if (!el || el.tagName !== 'IMG' || !el.src || !el.closest) { return; }
    var media = el.closest('.media');
    if (!media) { return; }
    // 捕获阶段就掐掉：插件把 window.open(data:...) 挂在这个 img 自己身上，
    // 让事件走到目标就等于又开一个打不开的标签页。
    e.preventDefault();
    e.stopPropagation();
    var nameEl = media.querySelector('.media__name');
    show(el.src, nameEl ? nameEl.textContent : '');
  }, true);

  function mount() { document.body.appendChild(box); }
  if (document.body) { mount(); } else { document.addEventListener('DOMContentLoaded', mount); }
})();
"""


def shot_viewer_snippet() -> str:
    """可直接插进报告 HTML 的 `<script>` 片段（带注入标记）。"""
    return f"<script {SHOT_VIEWER_MARKER}>{SHOT_VIEWER_JS}</script>"


DETAIL_CSS = (
    ".atpd{font:13px/1.6 system-ui,Segoe UI,sans-serif;color:#20242b;text-align:left}"
    ".atpd table{border-collapse:collapse;width:100%;margin:0}"
    ".atpd-st{border:1px solid #dfe3ec;background:#fff}"
    ".atpd-st th,.atpd-st td{border:1px solid #e7eaf1;padding:6px 9px;vertical-align:top;word-break:break-all}"
    ".atpd-st thead th{background:#f2f4f9;font-weight:600;white-space:nowrap;color:#4d586b}"
    ".atpd-st .atpd-m{white-space:nowrap;font-family:ui-monospace,Consolas,monospace}"
    ".atpd-st .atpd-url{font-family:ui-monospace,Consolas,monospace;max-width:420px}"
    ".atpd-det>td{background:#fafbfe}"
    ".atpd-b{display:inline-block;border-radius:999px;padding:1px 9px;background:#eef1f6;color:#4d586b;white-space:nowrap}"
    ".atpd-b.atpd-passed,.atpd-b.atpd-ok{background:#e4f7ed;color:#087443}"
    ".atpd-b.atpd-failed,.atpd-b.atpd-error{background:#fdeaea;color:#a32222}"
    ".atpd-b.atpd-skipped,.atpd-b.atpd-warn{background:#fdf3e2;color:#8a5a05}"
    ".atpd-sec{margin:6px 0;border:1px solid #e7eaf1;border-radius:6px;background:#fff}"
    ".atpd-sec>summary{cursor:pointer;padding:5px 9px;font-weight:600;color:#3c4657;background:#f6f8fc}"
    ".atpd-secbody{padding:8px 9px}"
    ".atpd-kv th{width:150px;text-align:left;font-weight:500;color:#5b657a}"
    ".atpd-kv th,.atpd-kv td{border:1px solid #eceff5;padding:4px 8px;vertical-align:top;word-break:break-all}"
    ".atpd-as th,.atpd-as td{border:1px solid #eceff5;padding:4px 8px;vertical-align:top;word-break:break-all}"
    ".atpd-as thead th{background:#f6f8fc;color:#4d586b;white-space:nowrap}"
    ".atpd-pre{margin:0;padding:6px 8px;background:#f6f8fc;border-radius:5px;"
    "white-space:pre-wrap;word-break:break-all;font-family:ui-monospace,Consolas,monospace;font-size:12px}"
    ".atpd-err{margin:6px 0;padding:7px 9px;background:#fdf3f3;border-left:3px solid #d84a4a;"
    "border-radius:5px;color:#a32222;white-space:pre-wrap;font-family:ui-monospace,Consolas,monospace}"
    # 提示（非失败）：前置被跳过之类"用例是通过的、但有件事没照你写的做"。
    # 色系跟着 .atpd-b.atpd-skipped 走（琥珀），不借用 .atpd-err 的红——那会让通过的
    # 用例在报告里看着像挂了。
    ".atpd-note{margin:6px 0;padding:7px 9px;background:#fdf7ea;border-left:3px solid #d9a13b;"
    "border-radius:5px;color:#8a5a05;white-space:pre-wrap}"
    ".atpd-empty{color:#98a1b3}"
    ".atpd-note{color:#7a839a;font-size:12px;margin:4px 0}"
    ".atpd-masked{background:#fdf3e2;color:#8a5a05;border-radius:4px;padding:0 5px;font-size:11px;font-weight:400}"
    ".atpd-shot{display:inline-block;margin:6px 6px 0 0}"
    ".atpd-shot img{max-width:280px;max-height:180px;border:1px solid #dfe3ec;border-radius:6px;display:block}"
)
