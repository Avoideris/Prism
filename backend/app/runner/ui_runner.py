"""UI 用例执行器（基于 Playwright，探测式安装）。

设计对齐 locust_runner 的渐进增强策略：
- 装了 playwright → 用同步 Playwright API 真跑 UI 步骤（click/fill/check/wait）。
- 没装 → 每步返回 skipped 并给出安装提示，用例整体 status=skipped（不伪装通过）。

UiStep 语义（与前端 case-editor/UI_ACTIONS 一致）：
    { action: click|fill|check|wait, element_id: int|null, value: str }

element_id 解析由调用方（execution._exec_one）把项目内 Element 查成
    { id, locator_type, locator_value, name }
传入 runner 的 run(steps, elements, start_url)。

结果结构与 ApiCaseRunner 对齐（CaseResult/StepResult），便于复用执行回写与 Allure 生成。
"""
from __future__ import annotations

import time
import re
import os
import subprocess
import sys
import tempfile
from pathlib import Path
from dataclasses import dataclass, field
from typing import Any

from app.config import settings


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
    return v  # 兜底：当作 css 选择器


def _step_name(idx: int, step: dict, el: dict | None) -> str:
    action = step.get("action", "?")
    el_name = el.get("name") if el else "（无元素）"
    label = {
        "goto": "打开页面",
        "click": "点击",
        "fill": "输入",
        "clear": "清空",
        "hover": "悬停",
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
    # 截图 URL 会经过浏览器、Next rewrite 和 Windows 编码层；文件名只保留 ASCII，
    # 避免中文路径在部分浏览器/代理链路中变成 404。
    cleaned = re.sub(r"[^0-9A-Za-z._-]+", "-", value).strip("-._")
    return cleaned[:80] or "ui-screenshot"


def _run_ui_assertions(page, specs: list[dict], elements: dict[int, dict], timeout_ms: int) -> list[dict[str, Any]]:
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
                locator = page.locator(_build_locator(element.get("locator_type", "xpath"), element.get("locator_value", "")))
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

    UI 用例将断言建模为普通步骤（而不是另一个断言面板），这样生成的步骤
    与 pytest-playwright 中的 ``expect(locator).to_*`` 语义一致，并天然带有
    Playwright 的自动等待和超时行为。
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
    timeout_ms: int = 15000,
) -> UiCaseResult:
    """执行单个 UI 用例。返回 UiCaseResult（结构对齐 ApiCaseRunner）。

    :param case: TestCase dict，含 name、url（起始页）、ui_steps
    :param elements: {element_id: {locator_type, locator_value, name}}
    :param base_url: 环境 base_url，拼接到 case.url 起始页
    """
    result = UiCaseResult(case_id=case.get("id", 0), name=case.get("name", ""))
    start = time.time()
    steps_raw = case.get("ui_steps") or []
    script_source = (case.get("script_source") or "").strip()
    start_url = case.get("url") or ""
    if start_url and not start_url.startswith("http") and base_url:
        start_url = base_url.rstrip("/") + "/" + start_url.lstrip("/")

    if not playwright_available():
        for i, s in enumerate(steps_raw, 1):
            el = elements.get(s.get("element_id")) if s.get("element_id") else None
            result.steps.append(
                UiStepResult(
                    name=_step_name(i, s, el),
                    status="skipped",
                    action=s.get("action", ""),
                    error="未安装 playwright（pip install playwright && playwright install chromium）",
                )
            )
        result.status = "skipped" if steps_raw else "passed"
        result.duration_ms = int((time.time() - start) * 1000)
        return result

    if script_source:
        return _run_recorded_pytest(case, script_source, headless=headless)

    # playwright 已装：真跑
    from playwright.sync_api import sync_playwright

    try:
        with sync_playwright() as p:
            browser = p.chromium.launch(headless=headless)
            page = browser.new_page()
            page.set_default_timeout(timeout_ms)

            if start_url:
                try:
                    page.goto(start_url, wait_until="domcontentloaded", timeout=timeout_ms)
                except Exception as exc:  # noqa: BLE001
                    result.status = "failed"
                    result.steps.append(
                        UiStepResult(
                            name="打开起始页", status="failed",
                            error=f"导航失败: {exc}", duration_ms=0,
                        )
                    )
                    browser.close()
                    result.duration_ms = int((time.time() - start) * 1000)
                    return result

            for i, s in enumerate(steps_raw, 1):
                el = elements.get(s.get("element_id")) if s.get("element_id") else None
                name = _step_name(i, s, el)
                action = s.get("action", "")
                value = s.get("value", "") or ""

                loc_expr = ""
                if el:
                    loc_expr = _build_locator(
                        el.get("locator_type", "xpath"), el.get("locator_value", "")
                    )

                t0 = time.time()
                sr = UiStepResult(
                    name=name, status="passed", action=action,
                    locator=loc_expr, value=value,
                )
                try:
                    step_timeout = s.get("timeout_ms")
                    page.set_default_timeout(
                        int(step_timeout)
                        if isinstance(step_timeout, (int, float)) and step_timeout > 0
                        else timeout_ms
                    )
                    if action == "goto":
                        target_url = value
                        if target_url and not target_url.startswith("http") and base_url:
                            target_url = base_url.rstrip("/") + "/" + target_url.lstrip("/")
                        if not target_url:
                            raise RuntimeError("打开页面步骤未填写页面地址")
                        page.goto(target_url, wait_until="domcontentloaded")
                    elif action == "wait":
                        page.wait_for_timeout(int(value) if value else 0)
                    elif action == "screenshot":
                        screenshot_dir = Path(settings.UPLOAD_DIR, "ui-screenshots")
                        screenshot_dir.mkdir(parents=True, exist_ok=True)
                        stamp = time.strftime("%Y%m%d-%H%M%S")
                        filename = f"{_safe_filename(result.name)}-{result.case_id}-{stamp}-{i}.png"
                        target = screenshot_dir / filename
                        page.screenshot(path=str(target), full_page=True)
                        sr.artifacts.append({
                            "type": "screenshot",
                            "name": filename,
                            "path": str(target.resolve()),
                            "url": f"{settings.UPLOAD_PUBLIC_PREFIX}/ui-screenshots/{filename}",
                        })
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
                        except Exception as exc:  # noqa: BLE001
                            sr.assertions.append({
                                "type": action.removeprefix("expect_"),
                                "expected": value,
                                "status": "failed",
                                "error": str(exc),
                            })
                            raise
                    elif not el or not loc_expr:
                        raise RuntimeError(f"步骤「{name}」未引用有效元素定位器")
                    elif action == "click":
                        page.click(loc_expr)
                    elif action == "fill":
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
                    ))
                    failed_assertion = next(
                        (item for item in sr.assertions if item.get("status") == "failed"),
                        None,
                    )
                    if failed_assertion:
                        raise AssertionError(failed_assertion.get("error") or "UI 断言失败")
                except Exception as exc:  # noqa: BLE001
                    sr.status = "failed"
                    sr.error = str(exc)
                sr.duration_ms = int((time.time() - t0) * 1000)
                result.steps.append(sr)
                if sr.status == "failed" and not s.get("continue_on_failure"):
                    break  # 首步失败即终止（与 API 用例一致）

            browser.close()
    except Exception as exc:  # noqa: BLE001
        # 浏览器启动级失败
        result.status = "error"
        result.steps.append(
            UiStepResult(name="启动浏览器", status="error", error=str(exc))
        )

    if result.steps and result.status == "passed":
        if any(s.status == "failed" for s in result.steps):
            result.status = "failed"
        elif all(s.status == "skipped" for s in result.steps):
            result.status = "skipped"
    result.duration_ms = int((time.time() - start) * 1000)
    return result


def _run_recorded_pytest(case: dict, script_source: str, headless: bool = True) -> UiCaseResult:
    """在隔离临时目录中执行 Playwright codegen 生成的 pytest 脚本。"""
    result = UiCaseResult(case_id=case.get("id", 0), name=case.get("name", ""))
    started = time.time()
    step = UiStepResult(name="执行录制脚本", status="passed", action="pytest-playwright")
    try:
        with tempfile.TemporaryDirectory(prefix="prism-recorded-") as temp_dir:
            script_path = Path(temp_dir, "test_recorded.py")
            script_path.write_text(script_source, encoding="utf-8")
            command = [sys.executable, "-m", "pytest", str(script_path), "-q", "--tb=short"]
            if not headless:
                command.append("--headed")
            env = os.environ.copy()
            env["PYTHONUTF8"] = "1"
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
