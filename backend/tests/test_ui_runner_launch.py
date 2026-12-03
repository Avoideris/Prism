"""UI 执行器的「浏览器起不起来」与「失败说不说得清」两件事。

背景（本轮真实故障）：Windows 上 uvicorn 带 --reload 启动时会把**全局**事件循环策略
换成 WindowsSelectorEventLoopPolicy，而 Playwright 同步 API 在自己线程里
asyncio.new_event_loop() 拿到的就是 Selector 循环 —— 起 node 驱动进程时直接
raise NotImplementedError，且该异常 str() 为空串。于是执行记录里只有一条
「启动浏览器 失败」，错误一片空白，任何 UI 用例都跑不了（录制用例改成走步骤引擎后
第一次暴露出来，此前录制用例走的是 pytest 子进程，不吃这个坑）。

所以这里锁两层：
1. Selector 策略下也必须能起驱动，并且用完把策略还回去（不能污染 uvicorn）。
2. 空消息异常、超时失败都必须留下可读的原因。
"""
from __future__ import annotations

import asyncio
import functools
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace

import pytest

from app.runner import ui_runner
from app.runner.ui_runner import (
    _exc_text,
    _launch_error_text,
    _locator_diagnosis,
    _playwright_driver,
    _step_error_text,
    playwright_available,
    run_ui_case,
)

WINDOWS_ONLY = pytest.mark.skipif(
    sys.platform != "win32", reason="Selector 策略起不了子进程是 Windows 特有行为"
)


@functools.lru_cache(maxsize=1)
def _chromium_ready() -> bool:
    """浏览器内核是否已下载（没下载时只跳过真跑的两条，不让整份用例失败）。"""
    if not playwright_available():
        return False
    try:
        with _playwright_driver() as p:
            browser = p.chromium.launch(headless=True)
            browser.close()
        return True
    except Exception:  # noqa: BLE001
        return False


@pytest.fixture
def slow_page():
    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            if self.path == "/slow.js":
                time.sleep(0.35)
                body, kind = b"", "application/javascript"
            else:
                body = b'<html><head><script src="/slow.js"></script></head><body><div id="ready">OK</div></body></html>'
                kind = "text/html"
            self.send_response(200)
            self.send_header("Content-Type", kind)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            try:
                self.wfile.write(body)
            except BrokenPipeError:
                pass

        def log_message(self, *_args):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    worker = threading.Thread(target=server.serve_forever, daemon=True)
    worker.start()
    try:
        yield f"http://127.0.0.1:{server.server_port}/"
    finally:
        server.shutdown()
        worker.join()
        server.server_close()


@pytest.mark.parametrize("entry", ["start", "goto", "reload"])
def test_slow_page_does_not_inherit_short_action_timeout(slow_page, entry):
    if not _chromium_ready():
        pytest.skip("未下载 chromium 内核")
    steps = [{"name": "ready", "action": "expect_visible", "selector_type": "css",
              "selector": "#ready", "timeout_ms": 1000}]
    if entry == "goto":
        steps.insert(0, {"name": "open", "action": "goto", "value": slow_page})
    if entry == "reload":
        steps.insert(0, {"name": "reload", "action": "reload"})
    case = {"id": 1, "name": "slow navigation", "case_type": "ui",
            "url": slow_page if entry != "goto" else "", "ui_steps": steps}

    result = run_ui_case(case, {}, timeout_ms=150)

    assert result.status == "passed", [(step.name, step.error) for step in result.steps]


def test_explicit_navigation_step_timeout_still_applies(slow_page):
    if not _chromium_ready():
        pytest.skip("未下载 chromium 内核")
    case = {"id": 1, "name": "short navigation", "case_type": "ui", "url": "",
            "ui_steps": [{"name": "open", "action": "goto", "value": slow_page, "timeout_ms": 150}]}
    result = run_ui_case(case, {}, variables={"AI_LOGIN_PASSWORD": "test-secret"})

    assert result.status == "failed"
    assert "Timeout" in (result.steps[0].error or "")


@pytest.fixture
def selector_policy():
    """把进程装扮成 `uvicorn --reload`：全局策略换成 Selector，测完还原。"""
    previous = asyncio.get_event_loop_policy()
    asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())
    try:
        yield
    finally:
        asyncio.set_event_loop_policy(previous)


# ==================== 1. 事件循环策略 ====================
@WINDOWS_ONLY
@pytest.mark.skipif(not playwright_available(), reason="未安装 playwright")
def test_driver_starts_under_selector_policy(selector_policy):
    """Selector 策略下驱动必须能起来 —— 这正是本轮「启动浏览器失败、错误为空」的原点。"""
    with _playwright_driver() as p:
        assert p.chromium is not None


@WINDOWS_ONLY
@pytest.mark.skipif(not playwright_available(), reason="未安装 playwright")
def test_policy_is_restored_after_driver_start(selector_policy):
    """临时换策略只为建驱动循环，出来必须还原，否则会影响 uvicorn 的 reload/多进程。"""
    with _playwright_driver():
        pass
    assert isinstance(
        asyncio.get_event_loop_policy(), asyncio.WindowsSelectorEventLoopPolicy
    )


@WINDOWS_ONLY
def test_run_ui_case_runs_steps_under_selector_policy(selector_policy):
    """端到端：Selector 策略下整条用例真跑（这条挂了就等于用户界面上那次失败）。"""
    if not _chromium_ready():
        pytest.skip("未下载 chromium 内核（playwright install chromium）")

    html = (
        "data:text/html,<html><body><input id='a'>"
        "<button id='b'>点我</button><p id='out'>hello</p></body></html>"
    )
    case = {
        "id": 1,
        "name": "本地 UI 用例",
        "case_type": "ui",
        "url": "",
        "ui_steps": [
            {"title": "打开本地页面", "action": "goto", "value": html, "element_id": None},
            {"title": "输入内容", "action": "fill", "value": "abc", "element_id": 1},
            {"title": "点击按钮", "action": "click", "value": "", "element_id": 2},
            {"title": "校验文本", "action": "check", "value": "hello", "element_id": 3},
        ],
    }
    elements = {
        1: {"locator_type": "css", "locator_value": "#a", "name": "输入框"},
        2: {"locator_type": "css", "locator_value": "#b", "name": "按钮"},
        3: {"locator_type": "css", "locator_value": "#out", "name": "结果"},
    }

    result = run_ui_case(case, elements, "", timeout_ms=5000)

    assert [s.status for s in result.steps] == ["passed"] * 4, [
        (s.name, s.error) for s in result.steps
    ]
    assert result.status == "passed"


@WINDOWS_ONLY
def test_missing_locator_reports_reason_not_bare_timeout(selector_policy):
    """定位器失效时，错误里必须写清「没有匹配的元素」，而不是光一句 Timeout。"""
    if not _chromium_ready():
        pytest.skip("未下载 chromium 内核（playwright install chromium）")

    case = {
        "id": 2,
        "name": "定位器失效",
        "case_type": "ui",
        "url": "",
        "ui_steps": [
            {"title": "打开本地页面", "action": "goto",
             "value": "data:text/html,<html><body><p>hi</p></body></html>", "element_id": None},
            {"title": "点击不存在的元素", "action": "click", "value": "", "element_id": 1,
             "timeout_ms": 1500},
        ],
    }
    elements = {1: {"locator_type": "css", "locator_value": "#nope", "name": "幽灵元素"}}

    result = run_ui_case(case, elements, "", timeout_ms=1500)

    failed = result.steps[-1]
    assert failed.status == "failed"
    assert "#nope" in failed.error
    assert "没有匹配该定位器的元素" in failed.error


@WINDOWS_ONLY
def test_failed_step_auto_captures_screenshot(selector_policy, monkeypatch, tmp_path):
    """失败自动截图：**步骤超时再短也要截到**。

    会失败的步骤（点不到的元素、expect_* 断言）常故意设一两秒超时，而那恰恰是最需要
    一张图的时刻。截图若继承步骤超时就会反过来——实测 1.5s 的步骤超时下整页截图在
    1525ms 上抛 TimeoutError，异常又被外层 try 吞掉，症状是「图静默消失」。
    所以 `_capture_screenshot` 显式给自己的 timeout（SCREENSHOT_TIMEOUT_MS）。
    """
    if not _chromium_ready():
        pytest.skip("未下载 chromium 内核（playwright install chromium）")

    # 截到临时目录：单测不该往 uploads/ 里堆图
    monkeypatch.setattr(
        ui_runner,
        "settings",
        SimpleNamespace(UPLOAD_DIR=str(tmp_path),
        UPLOAD_UI_SCREENSHOTS_SUBDIR="ui-screenshots", UPLOAD_PUBLIC_PREFIX="/uploads"),
    )
    case = {
        "id": 3,
        "name": "失败截图",
        "case_type": "ui",
        "url": "",
        "ui_steps": [
            {"title": "打开本地页面", "action": "goto",
             "value": "data:text/html,<html><body><p>hi</p></body></html>", "element_id": None},
            {"title": "点击不存在的元素", "action": "click", "value": "", "element_id": 1,
             "timeout_ms": 1500},
        ],
    }
    elements = {1: {"locator_type": "css", "locator_value": "#nope", "name": "幽灵元素"}}

    result = run_ui_case(case, elements, "", timeout_ms=1500)

    failed = result.steps[-1]
    shots = [a for a in failed.artifacts if a.get("type") == "screenshot"]
    assert len(shots) == 1, f"失败步骤没有自动截图：{failed.artifacts}"
    assert shots[0]["name"].endswith("-failure.png")
    saved = Path(shots[0]["path"])
    assert saved.is_absolute() and saved.stat().st_size > 0
    assert shots[0]["url"] == f"/execution/screenshots/{shots[0]['name']}"
    # 截图成功时不许往失败原因里掺东西（原因首行永远是真正的失败原因）
    assert "截图" not in failed.error
    # 没截到的那条路径也不许静默：只在真失败时才追加说明
    assert "自动截图未取到" not in failed.error


def test_capture_screenshot_does_not_inherit_step_timeout(monkeypatch, tmp_path):
    """不开浏览器也要钉住这条：截图必须带自己的 timeout，且是全页图。"""
    seen: dict = {}

    class _ShotPage:
        def screenshot(self, **kwargs):
            seen.update(kwargs)
            Path(kwargs["path"]).write_bytes(b"\x89PNG\r\n\x1a\n")

    monkeypatch.setattr(
        ui_runner,
        "settings",
        SimpleNamespace(UPLOAD_DIR=str(tmp_path),
        UPLOAD_UI_SCREENSHOTS_SUBDIR="ui-screenshots", UPLOAD_PUBLIC_PREFIX="/uploads"),
    )
    art = ui_runner._capture_screenshot(_ShotPage(), "登录 冒烟/回归", 7, 3, tag="failure")

    assert seen["timeout"] == ui_runner.SCREENSHOT_TIMEOUT_MS
    assert seen["full_page"] is True
    assert art["name"].endswith("-3-failure.png")
    # 文件名只留 ASCII（中文路径在部分浏览器/代理链路上会 404）
    assert art["name"].isascii()
    assert Path(art["path"]).is_absolute()


def test_masked_screenshot_hides_and_restores_sensitive_fields(monkeypatch, tmp_path):
    class Locator:
        def __init__(self, state):
            self.state = state

        def evaluate_all(self, expression, arg=None):
            if "els => els.map" in expression:
                return [dict(self.state)]
            if "els => els.forEach" in expression:
                self.state["value"] = "********"
                self.state["cssText"] = "-webkit-text-security: disc !important;"
                return None
            self.state.update(arg[0])

    class Page:
        def __init__(self):
            self.fields = {"#username": {"value": "private-user", "text": "", "cssText": "", "isInput": True},
                           "input[type='password']": {"value": "private-password", "text": "", "cssText": "", "isInput": True}}
            self.screenshot_values = None

        def locator(self, selector):
            return Locator(self.fields[selector]) if selector in self.fields else Locator({})

        def screenshot(self, **kwargs):
            self.screenshot_values = [self.fields["#username"]["value"], self.fields["input[type='password']"]["value"]]
            Path(kwargs["path"]).write_bytes(b"png")

    monkeypatch.setattr(ui_runner, "settings", SimpleNamespace(UPLOAD_DIR=str(tmp_path),
        UPLOAD_UI_SCREENSHOTS_SUBDIR="ui-screenshots", UPLOAD_PUBLIC_PREFIX="/uploads"))
    page = Page()
    ui_runner._capture_masked_screenshot(page, "login", 9, 1, tag="step", sensitive_locators=["#username"])
    assert page.screenshot_values == ["********", "********"]
    assert page.fields["#username"]["value"] == "private-user"
    assert page.fields["input[type='password']"]["value"] == "private-password"


# ==================== 2. 失败文案 ====================
def test_exc_text_keeps_type_when_message_is_empty():
    """NotImplementedError 的 str() 是空串 —— 直接写进结果就是「失败，原因空白」。"""
    assert _exc_text(NotImplementedError()) == "NotImplementedError（无异常信息）"
    assert _exc_text(RuntimeError("boom")) == "boom"


def test_navigation_error_redacts_login_secrets(monkeypatch):
    from contextlib import contextmanager

    secret = "synthetic-ui-password"

    class Page:
        def set_default_timeout(self, _timeout): pass
        def on(self, *_args): pass
        def goto(self, _url, **_kwargs): raise RuntimeError(f"navigation failed for {secret}")

    class Browser:
        def new_page(self): return Page()
        def close(self): pass

    class Chromium:
        def launch(self, **_kwargs): return Browser()

    class Driver:
        chromium = Chromium()

    @contextmanager
    def driver():
        yield Driver()

    monkeypatch.setattr(ui_runner, "playwright_available", lambda: True)
    monkeypatch.setattr(ui_runner, "_playwright_driver", driver)
    result = run_ui_case(
        {"id": 8, "name": "redacted navigation", "url": "https://example.test/", "ui_steps": []},
        {}, variables={"AI_LOGIN_PASSWORD": secret},
    )

    error = result.steps[0].error
    assert error.startswith("导航失败: navigation failed for ")
    assert "[已隐藏]" in error
    assert secret not in error


def test_relative_start_url_error_redacts_login_secrets(monkeypatch):
    secret = "synthetic-start-page-secret"
    monkeypatch.setattr(ui_runner, "playwright_available", lambda: True)
    result = run_ui_case(
        {"id": 10, "name": "redacted start URL", "url": secret, "ui_steps": []},
        {}, variables={"AI_LOGIN_PASSWORD": secret},
    )

    error = result.steps[0].error
    assert "相对路径" in error
    assert "base_url" in error
    assert "[已隐藏]" in error
    assert secret not in error


def test_browser_launch_error_redacts_login_secrets(monkeypatch):
    from contextlib import contextmanager

    secret = "synthetic-browser-secret"

    class Chromium:
        def launch(self, **_kwargs): raise RuntimeError(f"browser launch failed with {secret}")

    class Driver:
        chromium = Chromium()

    @contextmanager
    def driver():
        yield Driver()

    monkeypatch.setattr(ui_runner, "playwright_available", lambda: True)
    monkeypatch.setattr(ui_runner, "_playwright_driver", driver)
    result = run_ui_case(
        {"id": 9, "name": "redacted launch", "url": "https://example.test/", "ui_steps": []},
        {}, variables={"AI_LOGIN_PASSWORD": secret},
    )

    error = result.steps[0].error
    assert error.startswith("browser launch failed with ")
    assert "[已隐藏]" in error
    assert secret not in error


def test_launch_error_text_explains_event_loop_and_install():
    text = _launch_error_text(NotImplementedError())
    assert "子进程" in text and "SelectorEventLoop" in text

    hint = _launch_error_text(
        RuntimeError("Executable doesn't exist at C:\\ms-playwright\\chromium\\chrome.exe")
    )
    assert "playwright install chromium" in hint


class _FakeLocator:
    def __init__(self, count: int, visible: bool = True):
        self._count = count
        self._visible = visible

    def count(self) -> int:
        return self._count

    @property
    def first(self):
        return self

    def is_visible(self) -> bool:
        return self._visible


class _FakePage:
    def __init__(self, locator: _FakeLocator):
        self._locator = locator

    def locator(self, _expr: str) -> _FakeLocator:
        return self._locator


@pytest.mark.parametrize(
    ("locator", "expected"),
    [
        (_FakeLocator(0), "没有匹配该定位器的元素"),
        (_FakeLocator(3), "命中 3 个元素"),
        (_FakeLocator(1, visible=False), "不可见"),
        (_FakeLocator(1, visible=True), "被遮挡"),
    ],
)
def test_locator_diagnosis_splits_the_three_common_causes(locator, expected):
    assert expected in _locator_diagnosis(_FakePage(locator), "#x")


def test_step_error_text_only_decorates_timeouts():
    page = _FakePage(_FakeLocator(0))
    timeout = _step_error_text(TimeoutError("Timeout 15000ms exceeded."), page, "#x")
    assert "定位器: #x" in timeout and "没有匹配该定位器的元素" in timeout

    # 断言失败这类错误本身已经说清了，不该再加噪音
    plain = _step_error_text(AssertionError("未找到文本「hello」"), page, "#x")
    assert plain == "未找到文本「hello」"


def test_diagnosis_never_raises_when_probe_fails():
    class Boom:
        def locator(self, _expr):
            raise RuntimeError("driver gone")

    assert _locator_diagnosis(Boom(), "#x") == ""
    assert _step_error_text(TimeoutError("Timeout 1ms exceeded."), Boom(), "#x").startswith(
        "Timeout 1ms exceeded."
    )


# ── 步骤内联选择器：不建元素也能定位 ──
#
# 缺口：UiStep 原先只有 element_id，想试一个 xpath 必须先去元素管理建一条记录。
# 元素库存在的意义是复用，不该是「用一次也得先入库」的门槛。


def test_inline_selector_defaults_to_xpath():
    """缺 selector_type 时按 xpath 解释：手写选择器的场景里 xpath 占绝大多数。"""
    assert ui_runner.inline_locator({"selector": '//input[@id="u"]'}, None) == '//input[@id="u"]'


def test_inline_selector_honours_the_type():
    assert ui_runner.inline_locator({"selector_type": "css", "selector": "#u"}, None) == "#u"
    assert ui_runner.inline_locator({"selector_type": "id", "selector": "u"}, None) == "#u"


def test_inline_selector_does_not_double_prefix_xpath():
    """`xpath=//b` 已是完整表达式，再加一层前缀就成了 `xpath=xpath=//b`，恒不命中。"""
    assert ui_runner.inline_locator({"selector": "xpath=//b"}, None) == "xpath=//b"


def test_inline_selector_renders_variables():
    """`//tr[@data-id="${uid}"]` 是列表页定位某一行最自然的写法，必须先渲染再编译。

    不渲染的话 ${uid} 会当字面量参与匹配，报错却只说「定位不到」。
    """
    got = ui_runner.inline_locator({"selector": '//tr[@data-id="${uid}"]'}, {"uid": "42"})
    assert got == '//tr[@data-id="42"]'


def test_blank_inline_selector_is_treated_as_absent():
    """空白不能编译成 `xpath=`：那是个合法但恒不命中的表达式，会把「没填」伪装成「没找到」。"""
    for step in ({"selector": "   "}, {"selector": ""}, {}, None):
        assert ui_runner.inline_locator(step, None) == ""


def test_step_name_falls_back_to_the_inline_selector():
    """日志里「点击 //button[@id="ok"]」比「点击（无元素）」有用得多。"""
    name = ui_runner._step_name(1, {"action": "click", "selector": '//button[@id="ok"]'}, None)
    assert '//button[@id="ok"]' in name


def test_unresolved_variable_in_the_inline_selector_is_gated():
    """内联选择器里的未命中变量也要被占位符闸门拦住，而不是退化成「定位不到」。"""
    err = ui_runner.step_placeholder_error(
        {"action": "click", "selector": '//tr[@id="${nope}"]'}, None, {"other": "1"}
    )
    assert err and "nope" in err


# ---------------------------------------------------------------- 录制脚本路径
# 录制用例（codegen 产出的 pytest 脚本）靠 pytest-playwright 的 page fixture 跑。
# 这一节锁三件曾经真出过问题的事：缺插件要说人话、浏览器发行版要透传、失败要留图。

_REC_PASS = (
    "from playwright.sync_api import Page, expect\n\n\n"
    "def test_recorded(page: Page) -> None:\n"
    "    page.goto('data:text/html,<button id=\"ok\">ok</button>')\n"
    "    expect(page.locator('#ok')).to_be_visible()\n"
)


def test_missing_pytest_playwright_says_what_to_install(monkeypatch):
    """缺插件时 pytest 只会报 `unrecognized arguments: --headed`，看不出真因。

    所以自己先判一次，并且要同时给出两条出路（装插件 / 转成步骤）。
    """
    monkeypatch.setattr(ui_runner, "_pytest_playwright_available", lambda: False)
    res = ui_runner._run_recorded_pytest({"id": 1, "name": "rec"}, _REC_PASS)

    assert res.status == "failed"
    step = res.steps[0]
    assert "pytest-playwright" in (step.error or ""), step.error
    assert "重新生成 UI 步骤" in (step.error or ""), step.error


def test_recorded_command_passes_the_browser_channel(monkeypatch):
    """定时任务选了 chrome，录制脚本也得用 chrome —— 否则同一个任务两条路跑在不同内核上。

    同时钉住「channel 为空不拼该参数」：拼成 `--browser-channel=` 会让插件
    去找一个叫空串的发行版并立即失败（与 chromium.launch 同一个坑）。
    """
    seen: list[list[str]] = []

    class _Done:
        returncode = 0
        stdout = ""
        stderr = ""

    monkeypatch.setattr(ui_runner, "_pytest_playwright_available", lambda: True)
    monkeypatch.setattr(
        ui_runner.subprocess, "run", lambda cmd, **kw: seen.append(cmd) or _Done()
    )

    ui_runner._run_recorded_pytest({"id": 1, "name": "rec"}, _REC_PASS, browser_channel="chrome")
    assert "--browser-channel=chrome" in seen[-1]

    ui_runner._run_recorded_pytest({"id": 1, "name": "rec"}, _REC_PASS, browser_channel="")
    assert not [a for a in seen[-1] if a.startswith("--browser-channel")], seen[-1]

    # 失败截图开关必须一直在：没有它，录制脚本失败时除了 traceback 别无线索
    assert "--screenshot=only-on-failure" in seen[-1]


def test_recorded_artifacts_survive_the_temp_directory(tmp_path):
    """插件把图落在临时目录里，with 块一出去就被删了 —— 不搬走等于没截。"""
    shots = tmp_path / "artifacts" / "test_recorded"
    shots.mkdir(parents=True)
    (shots / "test-failed-1.png").write_bytes(b"\x89PNG\r\n\x1a\n fake")

    got = ui_runner._collect_recorded_artifacts(tmp_path / "artifacts", "录制用例", 7)

    assert len(got) == 1, got
    assert got[0]["type"] == "screenshot"
    assert Path(got[0]["path"]).exists(), "截图没被搬进 uploads"
    assert got[0]["url"].endswith(".png")
    Path(got[0]["path"]).unlink()


def test_collecting_artifacts_never_raises():
    """截图丢了不该把「脚本失败」改判成「执行器出错」——真因得留在原位。"""
    assert ui_runner._collect_recorded_artifacts(Path("这个目录不存在"), "c", 1) == []

def _effective_routes(router):
    from types import SimpleNamespace
    router = getattr(router, "router", router)
    result = []
    for route in router.routes:
        if hasattr(route, "effective_route_contexts"):
            result.extend(
                SimpleNamespace(
                    path=context.path_format,
                    methods=context.methods,
                    dependant=context.dependant,
                    original_route=context.original_route,
                )
                for context in route.effective_route_contexts()
            )
        else:
            result.append(route)
    return result
