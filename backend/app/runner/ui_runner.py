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
from dataclasses import dataclass, field
from typing import Any


@dataclass
class UiStepResult:
    name: str
    status: str  # passed / failed / skipped
    action: str = ""
    locator: str = ""
    value: str = ""
    error: str | None = None
    duration_ms: int = 0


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
    label = {"click": "点击", "fill": "输入", "check": "校验", "wait": "等待"}.get(action, action)
    return f"{idx}. {label} {el_name}".strip()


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
                    if action == "wait":
                        page.wait_for_timeout(int(value) if value else 0)
                    elif not el or not loc_expr:
                        raise RuntimeError(f"步骤「{name}」未引用有效元素定位器")
                    elif action == "click":
                        page.click(loc_expr)
                    elif action == "fill":
                        page.fill(loc_expr, value)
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
                except Exception as exc:  # noqa: BLE001
                    sr.status = "failed"
                    sr.error = str(exc)
                sr.duration_ms = int((time.time() - t0) * 1000)
                result.steps.append(sr)
                if sr.status == "failed":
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
