"""UI 用例执行器（基于 Playwright，探测式安装）。

- 装了 playwright → 用同步 Playwright API 真跑 UI 步骤（click/fill/check/wait）。
- 没装 → 每步返回 skipped 并给安装提示，用例整体 status=skipped（不伪装通过）。

UiStep：{ action: click|fill|check|wait, element_id: int|null, value: str }（与前端 UI_ACTIONS 一致）。
element_id 由调用方查成 { id, locator_type, locator_value, name } 传入。
结果结构与 ApiCaseRunner 对齐（CaseResult/StepResult），便于复用回写与 Allure 生成。
"""
from __future__ import annotations

from contextlib import contextmanager
import time
import re
import subprocess
import sys
import tempfile
from pathlib import Path
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import urlparse

from app.config import settings
from app.core.child_env import build_child_env
from app.runner.varsub import join_base_url, render_vars, unresolved_error

# 失败截图不继承步骤超时：会失败的步骤常设很短超时，而那恰恰最需要一张图（否则整页截图会超时静默消失）。
SCREENSHOT_TIMEOUT_MS = 30000
DEFAULT_NAVIGATION_TIMEOUT_MS = 45000


@dataclass
class UiStepResult:
    name: str
    status: str  # passed / failed / skipped
    action: str = ""
    locator: str = ""
    value: str = ""
    error: str | None = None
    duration_ms: int = 0
    assertions: list[dict[str, Any]] = field(default_factory=list)
    artifacts: list[dict[str, str]] = field(default_factory=list)
    # capture_api 步骤的提取详情：每条 {name, value, ok, jsonpath}，供结果页展示抓到了什么
    extractions: list[dict[str, Any]] = field(default_factory=list)


@dataclass
class UiCaseResult:
    case_id: int
    name: str
    status: str = "passed"
    steps: list[UiStepResult] = field(default_factory=list)
    duration_ms: int = 0


def playwright_available() -> bool:
    """探测 playwright 是否可 import（独立函数，避免 import 期强依赖）。"""
    try:
        import playwright  # noqa: F401

        return True
    except Exception:  # noqa: BLE001
        return False


def _build_locator(loc_type: str, loc_value: str) -> str:
    """把内部定位类型转成 Playwright locator 表达式。"""
    t = (loc_type or "xpath").lower()
    v = loc_value or ""
    if t == "xpath":
        return v if v.startswith("//") or v.startswith("xpath=") else f"xpath={v}"
    if t == "css":
        return v
    if t == "id":
        return f"#{v}" if not v.startswith("#") else v
    if t == "name":
        return f"[name='{v}']"
    if t == "text":
        return f"text={v}"
    if t == "placeholder":
        return f"[placeholder='{v}']"
    if t == "role":
        return f"role={v}"
    if t == "label":
        return f"label={v}"
    if t == "test_id":
        return f"[data-testid='{v}']"
    if t == "title":
        return f"[title='{v}']"
    if t == "alt":
        return f"[alt='{v}']"
    if t == "playwright":
        # 录制产出的原生表达式（可能含 ` >> ` 链），原样交给 Playwright
        return v
    return v  # 兜底：当作 css 选择器


def element_locator(
    el: dict | None,
    variables: dict[str, Any] | None,
    cache: dict[str, str] | None = None,
) -> str:
    """元素引用 → Playwright 表达式。先渲染变量再编译（否则 ${uid} 拿字面量匹配恒不命中、报"定位不到"）。

    locator_type 是受控枚举，不渲染。
    """
    if not el:
        return ""
    value = render_vars(el.get("locator_value", ""), variables, cache) or ""
    return _build_locator(el.get("locator_type", "xpath"), value)


def inline_locator(
    step: dict | None,
    variables: dict[str, Any] | None,
    cache: dict[str, str] | None = None,
) -> str:
    """步骤内联选择器 → Playwright 表达式（没引用元素时才用）。

    空白一律回空串：编译成 xpath= 是合法但恒不命中的表达式，会把"没填"伪装成"没找到"。
    """
    if not step:
        return ""
    raw = step.get("selector") or ""
    if not raw.strip():
        return ""
    value = render_vars(raw, variables, cache) or ""
    return _build_locator(step.get("selector_type", "xpath") or "xpath", value)


class _PlaceholderError(RuntimeError):
    """占位符未命中。单独一个类型，好让步骤循环跳过截图（截图要十几秒且毫无意义）。"""


def step_placeholder_error(
    step: dict | None,
    el: dict | None,
    variables: dict[str, Any] | None,
) -> str | None:
    """步骤级占位符闸门：未命中就在动手之前判失败（§5.33）。

    定位表达式两条来源都要看（元素引用 locator_value / 步骤 selector），否则未命中的变量会退化成"定位不到"。
    """
    step = step or {}
    return unresolved_error(
        {
            "步骤值": step.get("value", ""),
            "定位表达式": (el or {}).get("locator_value", "")
            if el
            else step.get("selector", ""),
        },
        variables,
        aborted="未执行该步骤",
    )




@contextmanager
def _playwright_driver():
    """启动 Playwright 同步驱动，绕开 uvicorn --reload 留下的事件循环策略。

    Windows 上 --reload 把全局策略换成 SelectorEventLoop，Playwright 起 node 驱动时 raise
    NotImplementedError（str() 为空串，界面只剩一句"启动浏览器失败"）。这里临时换回 Proactor、出来还原。
    """
    from playwright.sync_api import sync_playwright

    previous = None
    switched = False
    if sys.platform == "win32":
        import asyncio

        previous = asyncio.get_event_loop_policy()
        if not isinstance(previous, asyncio.WindowsProactorEventLoopPolicy):
            asyncio.set_event_loop_policy(asyncio.WindowsProactorEventLoopPolicy())
            switched = True
    try:
        with sync_playwright() as p:
            yield p
    finally:
        if switched and previous is not None:
            import asyncio

            asyncio.set_event_loop_policy(previous)


def _exc_text(exc: BaseException) -> str:
    """异常转人话。NotImplementedError 的 str() 是空串 —— 直接写进结果就是「失败，原因空白」。"""
    text = str(exc).strip()
    return text or f"{type(exc).__name__}（无异常信息）"


def _launch_error_text(exc: BaseException) -> str:
    """浏览器起不来时的定向提示：两种成因的处置办法完全不同，不能混成一句。"""
    text = _exc_text(exc)
    if isinstance(exc, NotImplementedError) or "NotImplementedError" in text:
        return (
            f"{text}；这是 Windows 上 SelectorEventLoop 起不了子进程导致的"
            "（uvicorn --reload 会把全局事件循环策略换成 Selector）"
        )
    lowered = text.lower().replace("\\", "/")
    if "executable doesn't exist" in lowered or "please run the following command" in lowered:
        # 路径落在 Playwright 自己的浏览器缓存里 = 自带内核没下载；
        # 判 chrome-win 会漏掉 ms-playwright/chromium/chrome.exe，把「没下内核」误导向「去装 Chrome」。
        bundled = "ms-playwright" in lowered or "chrome-win" in lowered
        if bundled:
            return f"{text}；未下载浏览器内核，请执行 playwright install chromium"
        return f"{text}；本机没装对应的 Edge/Chrome 发行版，或改用自带内核（浏览器选「默认」）"
    return text


def _locator_diagnosis(page, expr: str) -> str:
    """超时的三种常见成因分开说：没命中/命中多个/命中但点不到（探测本身绝不再抛异常）。"""
    try:
        locator = page.locator(expr)
        count = locator.count()
        if count == 0:
            return "没有匹配该定位器的元素"
        if count > 1:
            return f"命中 {count} 个元素（定位器不唯一，Playwright 会拒绝操作）"
        if not locator.first.is_visible():
            return "元素存在但不可见（可能未展开、在隐藏容器里，或尺寸为 0）"
        return "元素存在且可见，但操作被拦下（可能被遮挡，或页面仍在跳转）"
    except Exception:  # noqa: BLE001
        return ""


def _step_error_text(exc: BaseException, page, expr: str) -> str:
    """只给超时加料。断言失败这类错误本身已经说清了，再加诊断只是噪音。"""
    text = _exc_text(exc)
    is_timeout = "timeout" in text.lower() or type(exc).__name__ == "TimeoutError"
    if not is_timeout or not expr:
        return text
    diagnosis = _locator_diagnosis(page, expr)
    if not diagnosis:
        return text
    return f"{text}\n定位器: {expr}\n现场诊断: {diagnosis}"


def _capture_screenshot(page, case_name: str, case_id: int, idx: int, *, tag: str) -> dict[str, str]:
    """截一张整页图并返回 artifact。**显式给自己的 timeout**，不继承步骤超时。"""
    screenshot_dir = Path(settings.UPLOAD_DIR, "ui-screenshots")
    screenshot_dir.mkdir(parents=True, exist_ok=True)
    stamp = time.strftime("%Y%m%d-%H%M%S")
    filename = f"{_safe_filename(case_name)}-{case_id}-{stamp}-{idx}-{tag}.png"
    target = screenshot_dir / filename
    page.screenshot(path=str(target), full_page=True, timeout=SCREENSHOT_TIMEOUT_MS)
    return {
        "type": "screenshot",
        "name": filename,
        "path": str(target.resolve()),
        "url": f"/execution/screenshots/{filename}",
    }


def _capture_masked_screenshot(page, case_name: str, case_id: int, idx: int, *, tag: str, sensitive_locators: list[str]) -> dict[str, str]:
    selectors = ["input[type='password']", "input[autocomplete='current-password']", "input[autocomplete='new-password']"]
    selectors.extend(selector for selector in sensitive_locators if selector)
    saved: list[tuple[Any, list[dict[str, Any]]]] = []
    try:
        for selector in dict.fromkeys(selectors):
            locator = page.locator(selector)
            states = locator.evaluate_all("els => els.map(el => ({value: el.value, text: el.textContent, cssText: el.style.cssText, isInput: 'value' in el}))")
            if not states:
                continue
            saved.append((locator, states))
            locator.evaluate_all("els => els.forEach(el => { if ('value' in el) el.value = '********'; else el.textContent = '********'; el.style.setProperty('-webkit-text-security', 'disc', 'important'); el.style.setProperty('color', 'transparent', 'important'); el.style.setProperty('text-shadow', 'none', 'important'); })")
        return _capture_screenshot(page, case_name, case_id, idx, tag=tag)
    finally:
        for locator, states in reversed(saved):
            locator.evaluate_all("(els, states) => els.forEach((el, i) => { const state = states[i]; if (!state) return; if (state.isInput) el.value = state.value; else el.textContent = state.text; el.style.cssText = state.cssText; })", states)


def _parse_scroll_deltas(raw: str) -> tuple[int, int]:
    """滚动增量 `"dx,dy"` → (dx, dy) 像素。脏值当作不滚 (0, 0)，不抛（与录制侧同口径）。"""
    text = (raw or "").strip()
    if not text:
        return (0, 0)
    parts = text.split(",")

    def _one(token: str) -> int:
        try:
            return int(float(token.strip()))
        except (TypeError, ValueError):
            return 0

    dx = _one(parts[0]) if parts else 0
    dy = _one(parts[1]) if len(parts) > 1 else 0
    return (dx, dy)


# capture_api 的响应缓冲上限：条数 + 单体字节。超限丢最旧/跳过，防长用例把内存吃满。
_CAPTURE_MAX_ITEMS = 200
_CAPTURE_MAX_BYTES = 1024 * 1024  # 1MB


def _buffer_response(resp: Any, buf: list[dict[str, Any]]) -> None:
    """page.on('response') 回调：只缓冲 JSON 响应。绝不抛（回调抛异常会污染页面事件循环）。"""
    try:
        req = resp.request
        ctype = (resp.headers or {}).get("content-type", "")
        if "json" not in ctype.lower():
            return
        body = resp.body()  # bytes
        if body is None or len(body) > _CAPTURE_MAX_BYTES:
            return
        import json as _json

        try:
            parsed = _json.loads(body.decode("utf-8", "replace"))
        except (ValueError, TypeError):
            return
        buf.append(
            {
                "url": resp.url,
                "method": (req.method or "").upper(),
                "status": resp.status,
                "json": parsed,
                "ts": time.time(),
            }
        )
        # 环形：只留最近 N 条
        if len(buf) > _CAPTURE_MAX_ITEMS:
            del buf[: len(buf) - _CAPTURE_MAX_ITEMS]
    except Exception:  # noqa: BLE001 — 任何采集失败都不该打断被测页面
        pass


def _url_matches(pattern: str, url: str) -> bool:
    """URL 通配匹配：含 * 走 fnmatch（`**/api/*` 这类），否则按子串包含。空模式匹配一切。"""
    import fnmatch

    pattern = (pattern or "").strip()
    if not pattern:
        return True
    if "*" in pattern or "?" in pattern:
        # fnmatch 的 * 不跨 /，这里把 ** 归一成 * 再匹配，并额外做一次子串兜底
        norm = pattern.replace("**", "*")
        return fnmatch.fnmatch(url, norm) or fnmatch.fnmatch(url, f"*{norm}*")
    return pattern in url


def _find_captured(buf: list[dict[str, Any]], url_pattern: str, method: str) -> dict[str, Any] | None:
    """从缓冲里取**最近**一条匹配项（符合"我点搜索→抓刚才那次搜索"语义）。"""
    want_method = (method or "").strip().upper()
    for item in reversed(buf):
        if want_method and item["method"] != want_method:
            continue
        if _url_matches(url_pattern, item["url"]):
            return item
    return None


def _apply_api_extractors(payload: Any, extractors: list[dict]) -> tuple[dict[str, Any], list[dict]]:
    """按 JSONPath 从响应体提取字段。复用 api_runner 的 _jsonpath（通配/下标一致）。

    返回 (variables_update, details)。details 每条 {name, value, ok} 供结果展示。
    """
    from app.runner.api_runner import ApiCaseRunner

    out_vars: dict[str, Any] = {}
    details: list[dict] = []
    for ex in extractors or []:
        name = str(ex.get("name") or "").strip()
        path = str(ex.get("jsonpath") or "").strip()
        if not name or not path:
            continue
        value = ApiCaseRunner._jsonpath(payload, path)
        ok = value is not None
        if ok:
            out_vars[name] = value
        details.append({"name": name, "value": value, "ok": ok, "jsonpath": path})
    return out_vars, details


def _step_name(idx: int, step: dict, el: dict | None) -> str:
    action = step.get("action", "?")
    # 没引用元素时退回内联选择器原文：日志里显示实际选择器比"（无元素）"有用。
    el_name = el.get("name") if el else ((step.get("selector") or "").strip() or "（无元素）")
    label = {
        "goto": "打开页面",
        "reload": "刷新当前页面",
        "click": "点击",
        "fill": "输入",
        "clear": "清空",
        "hover": "悬停",
        "scroll": "滚动",
        "capture_api": "抓取接口",
        "check": "校验",
        "wait": "等待",
        "screenshot": "截图",
        "expect_visible": "断言元素可见",
        "expect_hidden": "断言元素隐藏",
        "expect_text": "断言文本相等",
        "expect_text_contains": "断言文本包含",
        "expect_value": "断言输入值相等",
        "expect_url": "断言 URL 包含",
        "expect_title": "断言标题包含",
        "expect_enabled": "断言元素已启用",
        "expect_disabled": "断言元素已禁用",
        "expect_checked": "断言元素已选中",
    }.get(action, action)
    return f"{idx}. {label} {el_name}".strip()


def _safe_filename(value: str) -> str:
    # 文件名只保留 ASCII：中文路径在部分浏览器/代理链路会变成 404。
    cleaned = re.sub(r"[^0-9A-Za-z._-]+", "-", value).strip("-._")
    return cleaned[:80] or "ui-screenshot"


def _run_ui_assertions(
    page,
    specs: list[dict],
    elements: dict[int, dict],
    timeout_ms: int,
    variables: dict[str, Any] | None = None,
    cache: dict[str, str] | None = None,
) -> list[dict[str, Any]]:
    """执行步骤后的 Playwright 断言，返回可直接展示的逐条结果。"""
    out: list[dict[str, Any]] = []
    for spec in specs:
        assertion_type = str(spec.get("type") or "visible")
        expected = str(spec.get("expected") or "")
        item: dict[str, Any] = {"type": assertion_type, "expected": expected, "status": "passed"}
        try:
            locator = None
            if assertion_type in {"visible", "hidden", "text_contains", "text_equals", "value_equals"}:
                element = elements.get(spec.get("element_id"))
                if not element:
                    raise AssertionError("断言未选择有效元素")
                locator = page.locator(element_locator(element, variables, cache))
            if assertion_type == "visible":
                locator.wait_for(state="visible", timeout=timeout_ms)
                item["actual"] = "visible"
            elif assertion_type == "hidden":
                locator.wait_for(state="hidden", timeout=timeout_ms)
                item["actual"] = "hidden"
            elif assertion_type == "text_contains":
                actual = locator.inner_text(timeout=timeout_ms)
                item["actual"] = actual
                if expected not in actual:
                    raise AssertionError(f"文本不包含 {expected!r}，实际为 {actual[:120]!r}")
            elif assertion_type == "text_equals":
                actual = locator.inner_text(timeout=timeout_ms)
                item["actual"] = actual
                if actual.strip() != expected:
                    raise AssertionError(f"文本不等于 {expected!r}，实际为 {actual[:120]!r}")
            elif assertion_type == "value_equals":
                actual = locator.input_value(timeout=timeout_ms)
                item["actual"] = actual
                if actual != expected:
                    raise AssertionError(f"输入值不等于 {expected!r}，实际为 {actual!r}")
            elif assertion_type == "url_contains":
                page.wait_for_function("expected => location.href.includes(expected)", arg=expected, timeout=timeout_ms)
                actual = page.url
                item["actual"] = actual
                if expected not in actual:
                    raise AssertionError(f"URL 不包含 {expected!r}，实际为 {actual!r}")
            elif assertion_type == "title_contains":
                page.wait_for_function("expected => document.title.includes(expected)", arg=expected, timeout=timeout_ms)
                actual = page.title()
                item["actual"] = actual
                if expected not in actual:
                    raise AssertionError(f"页面标题不包含 {expected!r}，实际为 {actual!r}")
            else:
                raise AssertionError(f"未知 UI 断言类型: {assertion_type}")
        except Exception as exc:  # noqa: BLE001
            item["status"] = "failed"
            item["error"] = str(exc)
        out.append(item)
    return out


def _run_expect_action(page, action: str, locator, value: str, timeout_ms: int) -> dict[str, Any] | None:
    """执行 UI 步骤中的 Playwright expect 动作。

    UI 用例把断言建模为普通步骤，与 pytest-playwright 的 expect(locator).to_* 语义一致、天然带自动等待。
    """
    if not action.startswith("expect_"):
        return None

    from playwright.sync_api import expect

    item: dict[str, Any] = {
        "type": action.removeprefix("expect_"),
        "expected": value,
        "status": "passed",
    }
    if action not in {"expect_url", "expect_title"} and locator is None:
        raise AssertionError("expect 断言未选择有效元素")

    if action == "expect_visible":
        expect(locator).to_be_visible(timeout=timeout_ms)
    elif action == "expect_hidden":
        expect(locator).to_be_hidden(timeout=timeout_ms)
    elif action == "expect_text":
        expect(locator).to_have_text(value, timeout=timeout_ms)
    elif action == "expect_text_contains":
        expect(locator).to_contain_text(value, timeout=timeout_ms)
    elif action == "expect_value":
        expect(locator).to_have_value(value, timeout=timeout_ms)
    elif action == "expect_enabled":
        expect(locator).to_be_enabled(timeout=timeout_ms)
    elif action == "expect_disabled":
        expect(locator).to_be_disabled(timeout=timeout_ms)
    elif action == "expect_checked":
        expect(locator).to_be_checked(timeout=timeout_ms)
    elif action == "expect_url":
        expect(page).to_have_url(re.compile(re.escape(value)), timeout=timeout_ms)
    elif action == "expect_title":
        expect(page).to_have_title(re.compile(re.escape(value)), timeout=timeout_ms)
    else:
        raise AssertionError(f"未知 expect 动作: {action}")
    return item


def run_ui_case(
    case: dict,
    elements: dict[int, dict[str, Any]],
    base_url: str = "",
    headless: bool = True,
    browser_channel: str | None = None,
    variables: dict[str, Any] | None = None,
    timeout_ms: int = 15000,
) -> UiCaseResult:
    """执行单个 UI 用例。返回 UiCaseResult（结构对齐 ApiCaseRunner）。

    :param case: TestCase dict，含 name、url（起始页）、ui_steps
    :param elements: {element_id: {locator_type, locator_value, name}}
    :param base_url: 环境 base_url，拼接到 case.url 起始页
    :param browser_channel: 浏览器发行版（chrome/msedge…）；空则用 Playwright 自带内核
    :param variables: 项目变量表，供 ${字段} 与内置函数渲染
    """
    result = UiCaseResult(case_id=case.get("id", 0), name=case.get("name", ""))
    start = time.time()
    # 可变副本：capture_api 步骤会 variables.update() 回写提取结果供后续步骤 ${var} 用。
    # 复制而非原地改，避免污染调用方（参数化 N 行共享同一 dict 时串值）。
    variables = dict(variables or {})
    private_values = [str(value) for key, value in variables.items()
                      if key in {"AI_LOGIN_USERNAME", "AI_LOGIN_PASSWORD"} and value]
    sensitive_locators: list[str] = []

    def redact(value: str) -> str:
        for secret in sorted(private_values, key=len, reverse=True):
            if secret == value or len(secret) >= 3:
                value = value.replace(secret, "[已隐藏]")
        return value

    steps_raw = case.get("ui_steps") or []
    # 作用域=整条用例：${$uuid} 多步骤同值，但不泄漏到下条用例（否则参数化 N 行拿 N 个相同 uuid 撞唯一约束）。
    eval_cache: dict[str, str] = {}
    # 录制脚本源码那处刻意不拦：JS 模板串里的 ${x} 是合法源码，在渲染层拒发会把纯录制用例全打死。
    script_source = case.get("script_source") or ""
    script_source = (render_vars(script_source, variables, eval_cache) or "").strip()
    start_url = render_vars(case.get("url") or "", variables, eval_cache) or ""
    # 判据用 is_absolute_url（在 join_base_url 里）：startswith("http") 会把 httpbin/foo 当完整地址、跳过拼接。
    start_url = join_base_url(base_url, start_url)

    # 起始页地址未命中 → 开浏览器前就判失败（否则拿 ${没命中的名字} 去 goto、报"导航失败"、真因丢失）。
    start_url_error = unresolved_error(
        {"起始页地址": start_url}, variables, aborted="未打开浏览器"
    )
    if start_url_error:
        result.status = "failed"
        result.steps.append(
            UiStepResult(name="打开起始页", status="failed", error=redact(start_url_error))
        )
        result.duration_ms = int((time.time() - start) * 1000)
        return result


    if not playwright_available():
        for i, s in enumerate(steps_raw, 1):
            el = elements.get(s.get("element_id")) if s.get("element_id") else None
            result.steps.append(
                UiStepResult(
                    name=_step_name(i, s, el),
                    status="skipped",
                    action=s.get("action", ""),
                    # 值照样渲染：跳过执行不等于跳过取值，日志里要看得出「本该填什么」
                    value=redact(render_vars(s.get("value", ""), variables, eval_cache) or ""),
                    locator=element_locator(el, variables, eval_cache)
                    or inline_locator(s, variables, eval_cache),
                    error="未安装 playwright（pip install playwright && playwright install chromium）",
                )
            )
        result.status = "skipped" if steps_raw else "passed"
        result.duration_ms = int((time.time() - start) * 1000)
        return result


    # 有步骤就走步骤引擎，录制脚本只作为未解析成步骤的老用例兜底。
    # 反过来（脚本优先）会让"按录制脚本重新生成步骤"失去意义（改了步骤却仍跑旧脚本）。
    if script_source and not steps_raw:
        return _run_recorded_pytest(
            case, script_source, headless=headless, browser_channel=browser_channel
        )

    # 相对起始页 + 没有 base_url = 拼不出完整地址，别开浏览器再报"导航失败"。
    # 排在 playwright 判定与录制分支之后（前者的 skipped 结果是排查参数化的线索，后者不用 start_url）。
    if start_url and not start_url.startswith("http"):
        result.status = "failed"
        result.steps.append(
            UiStepResult(
                name="打开起始页",
                status="failed",
                error=redact(
                    f"起始页地址「{start_url}」是相对路径，但没有可用的 base_url，"
                    "拼不出完整地址（通常是执行时没有选择环境，或所选环境没配 base_url）"
                ),
            )
        )
        result.duration_ms = int((time.time() - start) * 1000)
        return result


    # playwright 已装：真跑
    page = None
    try:
        with _playwright_driver() as p:
            # channel 为空绝不能拼成空串（Playwright 会拿空串去找发行版失败）。不传该关键字才是"用自带内核"。
            launch_kwargs: dict[str, Any] = {"headless": headless}
            if browser_channel:
                launch_kwargs["channel"] = browser_channel
            browser = p.chromium.launch(**launch_kwargs)
            page = browser.new_page()
            page.set_default_timeout(timeout_ms)
            # 网络响应缓冲：capture_api 步骤从这里取页面自己发出的匹配请求。
            # 只收 JSON，单体上限 1MB，环形保留最近 200 条（防内存爆）。
            captured: list[dict[str, Any]] = []
            page.on("response", lambda resp: _buffer_response(resp, captured))

            if start_url:
                try:
                    page.goto(
                        start_url, wait_until="domcontentloaded",
                        timeout=max(timeout_ms, DEFAULT_NAVIGATION_TIMEOUT_MS),
                    )
                except Exception as exc:  # noqa: BLE001
                    result.status = "failed"
                    result.steps.append(
                        UiStepResult(
                            name="打开起始页", status="failed",
                            error=redact(f"导航失败: {exc}"), duration_ms=0,
                        )
                    )
                    browser.close()
                    result.duration_ms = int((time.time() - start) * 1000)
                    return result

            for i, s in enumerate(steps_raw, 1):
                el = elements.get(s.get("element_id")) if s.get("element_id") else None
                name = _step_name(i, s, el)
                action = s.get("action", "")
                value = render_vars(s.get("value", "") or "", variables, eval_cache) or ""

                # 元素引用永远优先，没引用元素时才看步骤自己的选择器（两者只有一条生效，别以为能叠加）。
                loc_expr = element_locator(el, variables, eval_cache) or inline_locator(
                    s, variables, eval_cache
                )


                t0 = time.time()
                sr = UiStepResult(
                    name=name, status="passed", action=action,
                    locator=redact(loc_expr or ""), value=redact(value),
                )
                try:
                    # 占位符闸门：未命中就在动手之前判失败（§5.33），否则字面量送进被测系统、真因消失在 4xx 里。
                    gate = step_placeholder_error(s, el, variables)
                    if gate:
                        raise _PlaceholderError(gate)
                    step_timeout = s.get("timeout_ms")
                    page.set_default_timeout(
                        int(step_timeout)
                        if isinstance(step_timeout, (int, float)) and step_timeout > 0
                        else timeout_ms
                    )
                    navigation_timeout = (
                        int(step_timeout)
                        if isinstance(step_timeout, (int, float)) and step_timeout > 0
                        else max(timeout_ms, DEFAULT_NAVIGATION_TIMEOUT_MS)
                    )
                    if action == "goto":
                        target_url = value
                        if not target_url:
                            legacy_selector = str(s.get("selector") or "").strip()
                            parsed = urlparse(legacy_selector)
                            if parsed.scheme.lower() in {"http", "https"} and parsed.hostname:
                                target_url = legacy_selector
                        target_url = join_base_url(base_url, target_url)
                        if not target_url:
                            raise RuntimeError("打开页面步骤未填写页面地址")
                        sr.value = redact(target_url)
                        page.goto(target_url, wait_until="domcontentloaded", timeout=navigation_timeout)
                    elif action == "reload":
                        page.reload(wait_until="domcontentloaded", timeout=navigation_timeout)
                    elif action == "wait":
                        page.wait_for_timeout(int(value) if value else 0)
                    elif action == "screenshot":
                        sr.artifacts.append(_capture_masked_screenshot(
                            page, result.name, result.case_id, i, tag="step",
                            sensitive_locators=sensitive_locators,
                        ))
                    elif action in {"slide_drag", "slide_gap"}:
                        from app.runner.slider import perform_slider

                        sr.assertions.append(perform_slider(page, s, loc_expr, timeout_ms=timeout_ms))
                    elif action.startswith("expect_"):
                        try:
                            expect_result = _run_expect_action(
                                page,
                                action,
                                page.locator(loc_expr) if loc_expr else None,
                                value,
                                int(step_timeout)
                                if isinstance(step_timeout, (int, float)) and step_timeout > 0
                                else timeout_ms,
                            )
                            if expect_result:
                                sr.assertions.append(expect_result)
                                if expect_result.get("status") == "passed":
                                    try:
                                        sr.artifacts.append(_capture_masked_screenshot(
                                            page, result.name, result.case_id, i, tag="passed",
                                            sensitive_locators=sensitive_locators,
                                        ))
                                    except Exception:  # noqa: BLE001
                                        sr.error = "通过断言已验证，但自动截图未取到"
                        except Exception as exc:  # noqa: BLE001
                            sr.assertions.append({
                                "type": action.removeprefix("expect_"),
                                 "expected": redact(value),
                                "status": "failed",
                                 "error": redact(str(exc)),
                            })
                            raise
                    elif action == "scroll":
                        # 两形态：引用了元素就滚到它可见，否则按 value("dx,dy") 整页滚轮。
                        # 滚动可以不引用元素，所以必须排在「未引用元素定位器」守卫之前。
                        if loc_expr:
                            page.locator(loc_expr).scroll_into_view_if_needed()
                        else:
                            dx, dy = _parse_scroll_deltas(value)
                            page.mouse.wheel(dx, dy)
                    elif action == "capture_api":
                        # 抓取接口：el 是接口元素（只提供 api_match 匹配条件），
                        # 提取规则（抽哪些返回字段）来自步骤本身 s["extractors"]。
                        # 从网络缓冲取最近匹配项，提取返回字段写进 variables 供后续 ${var} 用。
                        # 排在「未引用元素定位器」守卫之前——接口元素没有 loc_expr。
                        if not el:
                            raise RuntimeError(f"步骤「{name}」未引用接口元素")
                        match = el.get("api_match") or {}
                        url_pattern = render_vars(str(match.get("url_pattern") or ""), variables, eval_cache) or ""
                        method = str(match.get("method") or "")
                        step_to = s.get("timeout_ms")
                        wait_ms = int(step_to) if isinstance(step_to, (int, float)) and step_to > 0 else timeout_ms
                        # 点击触发的请求可能还在路上：轮询等待窗口（默认用步骤/全局超时）。
                        deadline = time.time() + wait_ms / 1000.0
                        hit = _find_captured(captured, url_pattern, method)
                        while hit is None and time.time() < deadline:
                            page.wait_for_timeout(200)
                            hit = _find_captured(captured, url_pattern, method)
                        if hit is None:
                            raise RuntimeError(
                                f"未抓到匹配接口（{method or '任意'} {url_pattern or '任意URL'}）；"
                                f"已缓冲 {len(captured)} 条响应"
                            )
                        # 提取规则来自步骤（在用例编辑器里配），不再从元素取
                        extracted, details = _apply_api_extractors(hit["json"], s.get("extractors") or [])
                        variables.update(extracted)  # ★ 回写供后续步骤 ${var} 渲染
                        sr.extractions = details
                        missing = [d["name"] for d in details if not d["ok"]]
                        if missing:
                            raise AssertionError(f"接口已抓到但这些字段取不到：{', '.join(missing)}")
                    elif not loc_expr:
                        raise RuntimeError(f"步骤「{name}」未引用有效元素定位器")
                    elif action == "click":
                        page.click(loc_expr)
                    elif action == "fill":
                        if value in private_values and loc_expr:
                            sensitive_locators.append(loc_expr)
                        page.fill(loc_expr, value)
                    elif action == "clear":
                        page.fill(loc_expr, "")
                    elif action == "hover":
                        page.hover(loc_expr)
                    elif action == "check":
                        # 校验元素文本包含 value（不存在元素时退化为整页文本）
                        try:
                            got = page.locator(loc_expr).inner_text(timeout=timeout_ms)
                        except Exception:  # noqa: BLE001
                            got = page.content()
                        if value not in got:
                            raise AssertionError(f"未找到文本「{value}」（实际含: {got[:80]!r}…）")
                    else:
                        raise RuntimeError(f"未知 action: {action}")

                    sr.assertions.extend(_run_ui_assertions(
                        page,
                        s.get("assertions") or [],
                        elements,
                        timeout_ms,
                        variables,
                        eval_cache,
                    ))
                    failed_assertion = next(
                        (item for item in sr.assertions if item.get("status") == "failed"),
                        None,
                    )
                    if failed_assertion:
                        raise AssertionError(failed_assertion.get("error") or "UI 断言失败")
                except Exception as exc:  # noqa: BLE001
                    sr.status = "failed"
                    sr.error = redact(_step_error_text(exc, page, loc_expr))
                    # 占位符失败不截图：闸门在动手前拦下、页面没变化，而重页面截图要十几秒。
                    if not isinstance(exc, _PlaceholderError):
                        try:
                            sr.artifacts.append(
                                _capture_masked_screenshot(
                                    page, result.name, result.case_id, i, tag="failure",
                                    sensitive_locators=sensitive_locators,
                                )
                            )
                        except Exception:  # noqa: BLE001
                            # 截图失败不改写真因（首行永远是真因），但追一句说明、不静默。
                            sr.error = f"{sr.error}\n（自动截图未取到）"
                sr.duration_ms = int((time.time() - t0) * 1000)
                result.steps.append(sr)
                if sr.status == "failed" and not s.get("continue_on_failure"):
                    break  # 首步失败即终止（与 API 用例一致）

            browser.close()
    except Exception as exc:  # noqa: BLE001
        # 浏览器启动级失败
        result.status = "error"
        result.steps.append(
            UiStepResult(name="启动浏览器", status="error", error=redact(_launch_error_text(exc)))
        )

    if result.steps and result.status == "passed":
        if any(s.status == "failed" for s in result.steps):
            result.status = "failed"
        elif all(s.status == "skipped" for s in result.steps):
            result.status = "skipped"
    result.duration_ms = int((time.time() - start) * 1000)
    return result


def _collect_recorded_artifacts(shots_dir: Path, case_name: str, case_id: int) -> list[dict[str, str]]:
    """把 pytest-playwright 落在临时目录里的失败截图搬进 uploads（临时目录 with 块一出去就删）。

    绝不能抛：截图丢了不该把"脚本失败"改判成"执行器出错"。
    """
    out: list[dict[str, str]] = []
    try:
        if not shots_dir.exists():
            return out
        target_dir = Path(settings.UPLOAD_DIR, "ui-screenshots")
        target_dir.mkdir(parents=True, exist_ok=True)
        stamp = time.strftime("%Y%m%d-%H%M%S")
        for idx, src in enumerate(sorted(shots_dir.rglob("*.png")), 1):
            filename = f"{_safe_filename(case_name)}-{case_id}-{stamp}-rec{idx}.png"
            dest = target_dir / filename
            dest.write_bytes(src.read_bytes())
            out.append(
                {
                    "type": "screenshot",
                    "name": filename,
                    "path": str(dest.resolve()),
                    "url": f"/execution/screenshots/{filename}",
                }
            )
    except Exception:  # noqa: BLE001
        return out
    return out



class _RecordedScriptUnavailable(RuntimeError):
    """跑不了录制脚本（缺插件）。error 已经写好了，只借异常跳出 with 块。"""


def _pytest_playwright_available() -> bool:
    """录制脚本依赖 pytest-playwright 的 page fixture，缺了要能说出人话。"""
    try:
        import pytest_playwright  # noqa: F401

        return True
    except Exception:  # noqa: BLE001
        return False




def _run_recorded_pytest(
    case: dict,
    script_source: str,
    headless: bool = True,
    browser_channel: str | None = None,
) -> UiCaseResult:
    """在隔离临时目录中执行 Playwright codegen 生成的 pytest 脚本。"""
    result = UiCaseResult(case_id=case.get("id", 0), name=case.get("name", ""))
    started = time.time()
    step = UiStepResult(name="执行录制脚本", status="passed", action="pytest-playwright")
    try:
        with tempfile.TemporaryDirectory(prefix="prism-recorded-") as temp_dir:
            script_path = Path(temp_dir, "test_recorded.py")
            script_path.write_text(script_source, encoding="utf-8")
            # 截图先落临时目录，成功收编后再拷进 uploads（失败的跑法不该留垃圾在 uploads）
            shots_dir = Path(temp_dir, "artifacts")
            # codegen 脚本用 pytest-playwright 的 page fixture，没装时 pytest 报的两句话看不出真因，先自己判一次。
            if not _pytest_playwright_available():
                step.status = "failed"
                step.error = (
                    "未安装 pytest-playwright，无法执行录制脚本"
                    "（pip install pytest-playwright==0.9.0）；"
                    "也可以在用例里用「按录制脚本重新生成 UI 步骤」转成步骤后再执行"
                )
                raise _RecordedScriptUnavailable
            command = [
                sys.executable,
                "-m",
                "pytest",
                str(script_path),
                "-q",
                "--tb=short",
                # 临时目录用完即删，写 .pytest_cache 纯属浪费
                "-p",
                "no:cacheprovider",
                # 失败留一张图：录制脚本失败时除了 traceback 别无线索
                "--screenshot=only-on-failure",
                f"--output={shots_dir}",
            ]
            if not headless:
                command.append("--headed")
            # channel 为空不能拼成 --browser-channel=（会拿空串去找发行版，同 chromium.launch 的坑）。
            if browser_channel:
                command.append(f"--browser-channel={browser_channel}")
            # 用例脚本由用户写、pytest 会 import 它，环境里不能留 SECRET_KEY。
            env = build_child_env(extra={"PYTHONUTF8": "1"})
            completed = subprocess.run(
                command,
                cwd=temp_dir,
                env=env,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=300,
                check=False,
            )
            output = "\n".join(
                part.strip() for part in (completed.stdout, completed.stderr) if part.strip()
            )
            step.value = output[-6000:]
            if completed.returncode != 0:
                step.status = "failed"
                step.error = output[-2000:] or f"pytest 退出码 {completed.returncode}"
            # 插件把失败截图落在 --output 下的子目录里，收编进 uploads 才能在界面上看
            step.artifacts.extend(
                _collect_recorded_artifacts(shots_dir, result.name, result.case_id)
            )
    except _RecordedScriptUnavailable:
        pass  # error 在抛之前就写好了，这里只是跳出 with
    except subprocess.TimeoutExpired:
        step.status = "failed"
        step.error = "录制脚本执行超过 300 秒，已终止"
    except Exception as exc:  # noqa: BLE001
        step.status = "error"
        step.error = f"录制脚本启动失败: {exc}"
    step.duration_ms = int((time.time() - started) * 1000)
    result.steps.append(step)
    result.status = step.status
    result.duration_ms = step.duration_ms
    return result
