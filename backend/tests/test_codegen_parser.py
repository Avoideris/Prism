"""Playwright codegen 脚本 → UI 步骤解析器单元测试。

锁定「录制的操作要出现在步骤里」这条需求的核心契约：codegen 的每种写法都要么
变成一个步骤、要么产生一条明确的 warning，**不允许静默丢掉**。

这里同时把定位器串的形态钉死（`role=button[name="登录"i]` 这类），因为它要经过
`runner/ui_runner.py::_build_locator` 原样透传给 `page.locator()` —— 串一旦漂了
就是执行期恒不命中，而单测里看不出来。串的真实命中性由 _build_locator 侧保证，
本文件只保证解析结果稳定。
"""
from __future__ import annotations

import textwrap

from app.services.codegen_parser import parse_codegen_script


def _wrap(body: str) -> str:
    """包成 codegen --target=python-pytest 的真实产物形态。"""
    lines = "\n".join(f"    {line}" for line in textwrap.dedent(body).strip().splitlines())
    return f"from playwright.sync_api import Page, expect\n\n\ndef test_recorded(page: Page) -> None:\n{lines}\n"


def _parse(body: str):
    return parse_codegen_script(_wrap(body))


def test_typing_and_clicking_become_steps():
    """用户报的原始症状：输入了什么、点了什么都要进步骤。"""
    result = _parse(
        """
        page.goto("http://localhost:3066/login")
        page.get_by_role("textbox", name="用户名").fill("admin")
        page.get_by_placeholder("请输入密码").fill("admin123")
        page.get_by_role("button", name="登 录").click()
        """
    )
    assert result.warnings == []
    assert [(s.action, s.value) for s in result.steps] == [
        ("goto", "http://localhost:3066/login"),
        ("fill", "admin"),
        ("fill", "admin123"),
        ("click", ""),
    ]
    # 标题直接可读，不用用户自己补
    assert result.steps[1].title == "输入「用户名（textbox）」"
    assert result.steps[3].title == "点击「登 录（button）」"


def test_locator_types_map_to_expected_selectors():
    result = _parse(
        """
        page.get_by_role("textbox", name="用户名").click()
        page.get_by_role("cell", name="OK", exact=True).click()
        page.get_by_placeholder("请输入密码").click()
        page.get_by_text("保存成功").click()
        page.get_by_label("启用").click()
        page.get_by_test_id("save").click()
        page.get_by_title("刷新").click()
        page.get_by_alt_text("头像").click()
        page.locator("#search").click()
        page.locator("//div[@class='toast']").click()
        """
    )
    assert result.warnings == []
    assert [(s.locator.locator_type, s.locator.locator_value) for s in result.steps] == [
        # exact=False → i（忽略大小写、掐首尾空白），exact=True → s
        ("role", 'textbox[name="用户名"i]'),
        ("role", 'cell[name="OK"s]'),
        ("placeholder", "请输入密码"),
        ("text", "保存成功"),
        ("playwright", 'internal:label="启用"i'),
        ("playwright", 'internal:testid=[data-testid="save"s]'),
        ("playwright", 'internal:attr=[title="刷新"i]'),
        ("playwright", 'internal:attr=[alt="头像"i]'),
        ("css", "#search"),
        ("xpath", "//div[@class='toast']"),
    ]


def test_chained_locators_collapse_into_one_selector_string():
    """.first / .nth / .filter 链式必须整条保留 —— 丢掉修饰就会命中错元素。"""
    result = _parse(
        """
        page.get_by_role("row").filter(has_text="登录用例").get_by_role("button", name="编辑").click()
        page.get_by_text("保存成功").first.click()
        page.locator("li").nth(2).click()
        page.locator("tr").last.click()
        """
    )
    assert result.warnings == []
    assert [s.locator.locator_value for s in result.steps] == [
        'role=row >> internal:has-text="登录用例"i >> role=button[name="编辑"i]',
        "text=保存成功 >> nth=0",
        "li >> nth=2",
        "tr >> nth=-1",
    ]
    assert all(s.locator.locator_type == "playwright" for s in result.steps)


def test_check_maps_to_set_checked_not_check():
    """runner 里 ``check`` 是「校验文本包含」，勾选必须走 set_checked，否则语义撞车。"""
    result = _parse(
        """
        page.get_by_label("启用").check()
        page.get_by_label("启用").uncheck()
        """
    )
    assert [(s.action, s.value) for s in result.steps] == [
        ("set_checked", "true"),
        ("set_checked", "false"),
    ]


def test_keyboard_and_element_press():
    result = _parse(
        """
        page.keyboard.press("Enter")
        page.get_by_role("textbox", name="搜索").press("Control+A")
        """
    )
    assert result.warnings == []
    assert result.steps[0].action == "press"
    assert result.steps[0].value == "Enter"
    assert result.steps[0].locator is None  # 无元素 → 走全局键盘
    assert result.steps[1].action == "press"
    assert result.steps[1].locator is not None


def test_select_option_accepts_positional_and_keyword():
    result = _parse(
        """
        page.locator("#env").select_option("staging")
        page.locator("#env").select_option(label="生产")
        """
    )
    assert [(s.action, s.value) for s in result.steps] == [
        ("select_option", "staging"),
        ("select_option", "生产"),
    ]


def test_popup_becomes_switch_page_and_inner_click_is_kept():
    """新标签页：弹窗里的点击不能丢，且要补一步切页，否则后续步骤都作用在旧页上。"""
    result = _parse(
        """
        with page.expect_popup() as page1_info:
            page.get_by_role("link", name="文档").click()
        page1 = page1_info.value
        page1.get_by_role("button", name="关闭").click()
        """
    )
    assert result.warnings == []
    assert [s.action for s in result.steps] == ["click", "switch_page", "click"]
    assert result.steps[2].locator.locator_value == 'button[name="关闭"i]'


def test_assertions_map_to_expect_actions():
    result = _parse(
        """
        expect(page.get_by_role("heading", name="总览")).to_be_visible()
        expect(page.locator("#msg")).to_contain_text("成功")
        expect(page).to_have_title(re.compile("Prism"))
        """
    )
    assert result.warnings == []
    assert [(s.action, s.value) for s in result.steps] == [
        ("expect_visible", ""),
        ("expect_text_contains", "成功"),
        # codegen 默认把标题/URL 断言包在 re.compile 里，纯文本要能拆出来
        ("expect_title", "Prism"),
    ]
    assert result.steps[2].locator is None


def test_real_regex_assertion_is_reported_not_silently_escaped():
    """真正则塞进 expect_url 会被 re.escape 成字面量、永远不匹配 —— 宁可报出来。"""
    result = _parse('expect(page).to_have_url(re.compile(r"^.*/dashboard$"))')
    assert result.steps == []
    assert len(result.warnings) == 1
    assert "正则" in result.warnings[0]


def test_unsupported_lines_warn_with_line_number_and_source():
    result = _parse(
        """
        page.get_by_role("button", name="上传").set_input_files("a.png")
        page.mouse.click(10, 20)
        page.frame_locator("iframe").get_by_role("button").click()
        page.get_by_role("button", name="确定").click()
        """
    )
    # 不支持的行不影响后面的步骤继续解析
    assert [s.action for s in result.steps] == ["click"]
    assert len(result.warnings) == 3
    for warning, keyword in zip(result.warnings, ["文件上传", "鼠标", "iframe"]):
        assert keyword in warning
        assert warning.startswith("第 ")
    assert "set_input_files" in result.warnings[0]


def test_scroll_maps_from_wheel_and_scroll_into_view():
    """滚动两形态：整页 `page.mouse.wheel(dx, dy)` → scroll(value="dx,dy")，
    元素 `scroll_into_view_if_needed()` → scroll（带元素，无值）。坐标点击仍只报 warning。"""
    result = _parse(
        """
        page.mouse.wheel(0, 480)
        page.get_by_role("button", name="底部").scroll_into_view_if_needed()
        page.mouse.click(10, 20)
        """
    )
    assert [(s.action, s.value) for s in result.steps] == [
        ("scroll", "0,480"),
        ("scroll", ""),
    ]
    assert result.steps[0].locator is None
    assert result.steps[1].locator.locator_value == 'button[name="底部"i]'
    # 坐标点击没有可落的元素，仍如实报 warning、不静默丢
    assert len(result.warnings) == 1
    assert "鼠标" in result.warnings[0]


def test_harness_lines_are_skipped_silently():
    """浏览器/上下文管理不是用户操作，既不该变步骤也不该报 warning。"""
    result = parse_codegen_script(
        """
from playwright.sync_api import sync_playwright, expect


def run(playwright) -> None:
    browser = playwright.chromium.launch(headless=False)
    context = browser.new_context()
    page = context.new_page()
    page.goto("https://example.com")
    page.get_by_role("button", name="OK").click()
    page.wait_for_load_state()
    context.close()
    browser.close()
"""
    )
    assert result.warnings == []
    assert [s.action for s in result.steps] == ["goto", "click"]


def test_locators_deduped_in_order():
    """同一个元素点两次只该建一个 Element 行。"""
    result = _parse(
        """
        page.get_by_role("textbox", name="用户名").click()
        page.get_by_role("textbox", name="用户名").fill("admin")
        page.locator("#go").click()
        """
    )
    assert len(result.steps) == 3
    assert [loc.locator_value for loc in result.locators()] == ['textbox[name="用户名"i]', "#go"]


def test_empty_and_broken_scripts_do_not_raise():
    assert parse_codegen_script("").steps == []
    assert parse_codegen_script("   ").warnings == []
    broken = parse_codegen_script("def test(:\n  pass")
    assert broken.steps == []
    assert "语法解析失败" in broken.warnings[0]


def test_locator_fields_fit_db_columns():
    """Element.name 是 String(128)、locator_value 是 String(1024)：超长必须截断而不是插库炸。"""
    long_name = "很长的按钮名" * 40
    result = _parse(f'page.get_by_role("button", name="{long_name}").click()')
    locator = result.steps[0].locator
    assert len(locator.name) <= 128
    assert len(locator.locator_value) <= 1024
    assert len(result.steps[0].title) <= 128
