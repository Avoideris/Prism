"""录制契约层测试：定位器映射 + 动作 → 脚本 → 解析的**真实往返**。

为什么每条都要走完整往返（而不是断言生成的脚本文本长得对）：落库的
`(locator_type, locator_value)` 会被 `runner/ui_runner.py::_build_locator` 原样透传给
`page.locator()` —— 串一漂就是执行期恒不命中，而「脚本看着没问题」这种弱断言完全看不出来。
所以这里的断言一律是：`build()` 给出的类型/值 == `parse_codegen_script()` 从生成的脚本里
读回来的类型/值。
"""
import pytest

from app.services import recorder_locators as locators
from app.services.codegen_parser import parse_codegen_script, step_title
from app.services.recorder_script import (
    Action,
    action_from_payload,
    func_name,
    render_script,
    unsupported_notes,
)


def _record(actions, name="登录流程"):
    """动作 → 脚本 → 解析结果（往返的唯一出入口）。"""
    script = render_script(name, actions)
    return script, parse_codegen_script(script)


def _click(kind, args, **kwargs):
    return Action("click", locator=locators.build(kind, args), **kwargs)


@pytest.mark.parametrize(
    ("kind", "args", "element_type", "selector", "validation"),
    [
        ("testid", {"value": "submit"}, "css", '[data-testid="submit"]', '[data-testid="submit"]'),
        ("id", {"value": "user"}, "css", "#user", "#user"),
        # `#a.b` 会被当成 id+class：不安全的 id 必须回落属性选择器
        ("id", {"value": "a.b"}, "css", '[id="a.b"]', '[id="a.b"]'),
        ("name", {"value": "username"}, "css", '[name="username"]', '[name="username"]'),
        ("role", {"role": "button", "name": "登录"}, "role", 'button[name="登录"i]', 'role=button[name="登录"i]'),
        (
            "role",
            {"role": "button", "name": "登录", "exact": True},
            "role",
            'button[name="登录"s]',
            'role=button[name="登录"s]',
        ),
        ("role", {"role": "textbox"}, "role", "textbox", "role=textbox"),
        ("label", {"value": "用户名"}, "playwright", 'internal:label="用户名"i', 'internal:label="用户名"i'),
        (
            "placeholder",
            {"value": "请输入密码"},
            "placeholder",
            "请输入密码",
            'internal:attr=[placeholder="请输入密码"i]',
        ),
        ("text", {"value": "总览"}, "text", "总览", "text=总览"),
        ("text", {"value": "总览", "exact": True}, "playwright", 'text="总览"', 'text="总览"'),
        ("css", {"value": "div > span"}, "css", "div > span", "div > span"),
        ("css", {"value": "//div[@id='x']"}, "xpath", "//div[@id='x']", "//div[@id='x']"),
        ("id", {"value": "user", "nth": 2}, "playwright", "#user >> nth=2", "#user >> nth=2"),
        (
            "role",
            {"role": "button", "name": "登录", "nth": 1},
            "playwright",
            'role=button[name="登录"i] >> nth=1',
            'role=button[name="登录"i] >> nth=1',
        ),
    ],
)
def test_locator_kind_round_trip(kind, args, element_type, selector, validation):
    """每种定位器候选：落库类型/值 == 解析回来的类型/值，且校验串是引擎直接能吃的那条。"""
    spec = locators.build(kind, args)
    assert (spec.element_type, spec.selector) == (element_type, selector)
    assert spec.validation == validation

    _, parsed = _record([Action("click", locator=spec)])
    assert parsed.warnings == []
    assert [s.action for s in parsed.steps] == ["click"]

    found = parsed.locators()
    assert len(found) == 1
    assert (found[0].locator_type, found[0].locator_value) == (element_type, selector)
    assert found[0].name == spec.name
    # 面板上的标题与生成后的步骤标题必须是同一句（共用 step_title）
    assert parsed.steps[0].title == step_title("click", spec.name)


@pytest.mark.parametrize(
    ("action", "value", "expected_value"),
    [
        ("click", "", ""),
        ("dblclick", "", ""),
        ("fill", 'admin"x', 'admin"x'),
        ("clear", "", ""),
        ("hover", "", ""),
        ("press", "Enter", "Enter"),
        ("select_option", "华东", "华东"),
        ("set_checked", "true", "true"),
        ("set_checked", "false", "false"),
    ],
)
def test_element_action_round_trip(action, value, expected_value):
    """元素级动作：解析回来的动作名与值都要与录制上报的一致。"""
    spec = locators.build("id", {"value": "target"})
    _, parsed = _record([Action(action, locator=spec, value=value)])
    assert parsed.warnings == []
    assert [(s.action, s.value) for s in parsed.steps] == [(action, expected_value)]
    assert parsed.steps[0].locator is not None


def test_set_checked_uses_check_and_uncheck():
    """勾选 / 取消勾选在解析侧都落 set_checked，靠脚本方法区分。"""
    spec = locators.build("id", {"value": "agree"})
    checked, _ = _record([Action("set_checked", locator=spec, value="true")])
    unchecked, _ = _record([Action("set_checked", locator=spec, value="false")])
    assert ".check()" in checked
    assert ".uncheck()" in unchecked


def test_goto_round_trip():
    """首跳：URL 走 `page.goto`，解析回来是 goto 步骤且值就是 URL。"""
    _, parsed = _record([Action("goto", url="https://example.com/login?from=%E9%A6%96%E9%A1%B5")])
    assert parsed.warnings == []
    assert [(s.action, s.value) for s in parsed.steps] == [
        ("goto", "https://example.com/login?from=%E9%A6%96%E9%A1%B5")
    ]


def test_page_scroll_round_trip():
    """整页滚轮：无定位器，脚本走 `page.mouse.wheel(dx, dy)`，解析回来是 scroll 步骤且值是 "dx,dy"。"""
    script, parsed = _record([Action("scroll", value="120,300")])
    assert parsed.warnings == []
    assert "page.mouse.wheel(120, 300)" in script
    assert [(s.action, s.value) for s in parsed.steps] == [("scroll", "120,300")]
    assert parsed.steps[0].locator is None


def test_page_scroll_bad_value_falls_back_to_zero():
    """滚动像素脏值不炸：当作没滚（0,0），步骤仍被记下来。"""
    _, parsed = _record([Action("scroll", value="abc")])
    assert parsed.warnings == []
    assert [(s.action, s.value) for s in parsed.steps] == [("scroll", "0,0")]


def test_element_scroll_round_trip():
    """滚到元素可见：带定位器，脚本走 `scroll_into_view_if_needed()`，解析回来是 scroll + 该元素。"""
    spec = locators.build("id", {"value": "footer"})
    script, parsed = _record([Action("scroll", locator=spec)])
    assert parsed.warnings == []
    assert "#footer" in script and "scroll_into_view_if_needed()" in script
    assert [(s.action, s.value) for s in parsed.steps] == [("scroll", "")]
    assert parsed.steps[0].locator is not None
    assert parsed.steps[0].locator.locator_value == "#footer"


def test_scroll_action_from_payload_allows_missing_locator():
    """bridge 上报的整页滚轮没有定位器也要收下（不像 click 那样强制要定位器）。"""
    action = action_from_payload({"action": "scroll", "value": "0,500"})
    assert action.action == "scroll"
    assert action.value == "0,500"
    assert action.locator is None


def test_consecutive_fills_on_same_element_merge_to_last_value():
    """同元素连续输入合并成一步取末值（没人想在步骤里看「输入 a」「输入 ad」）。"""
    spec = locators.build("id", {"value": "user"})
    script, parsed = _record(
        [
            Action("goto", url="https://example.com"),
            Action("fill", locator=spec, value="a"),
            Action("fill", locator=spec, value="adm"),
            Action("fill", locator=spec, value="admin"),
        ]
    )
    assert parsed.warnings == []
    assert [(s.action, s.value) for s in parsed.steps] == [
        ("goto", "https://example.com"),
        ("fill", "admin"),
    ]
    assert script.count(".fill(") == 1
    assert len(parsed.locators()) == 1


def test_fills_on_different_elements_do_not_merge():
    """中间隔着别的元素就不合并 —— 合并了就是把两次输入揉成一次，语义变了。"""
    first = locators.build("id", {"value": "user"})
    second = locators.build("id", {"value": "pwd"})
    _, parsed = _record(
        [
            Action("fill", locator=first, value="admin"),
            Action("fill", locator=second, value="secret"),
        ]
    )
    assert [(s.action, s.value) for s in parsed.steps] == [("fill", "admin"), ("fill", "secret")]
    assert len(parsed.locators()) == 2


def test_quotes_and_chinese_survive_the_round_trip():
    """中文与引号不能被转义坏（中文变 \\uXXXX 就是匹配不到）。"""
    spec = locators.build("placeholder", {"value": '他说："你好"'})
    script, parsed = _record([Action("fill", locator=spec, value='a"b\\c 中文')])

    assert parsed.warnings == []
    assert parsed.steps[0].value == 'a"b\\c 中文'
    assert parsed.steps[0].locator.locator_value == '他说："你好"'
    assert "\\u" not in script


def test_empty_actions_still_produce_a_parsable_script():
    """一条动作都没录到：脚本仍要合法（`def` 后面不能空），解析出 0 步 0 警告。"""
    script, parsed = _record([])
    assert parsed.warnings == []
    assert parsed.steps == []
    assert "pass" in script


def test_popup_switches_following_steps_to_the_new_page():
    """新标签页：触发的点击在前、`switch_page` 在后，后续步骤记在新页面上。"""
    script, parsed = _record(
        [
            Action("goto", url="https://example.com"),
            _click("id", {"value": "open-detail"}, popup_after=True),
            _click("text", {"value": "详情"}),
        ]
    )
    assert parsed.warnings == []
    assert [s.action for s in parsed.steps] == ["goto", "click", "switch_page", "click"]
    assert parsed.steps[1].locator.locator_value == "#open-detail"
    assert parsed.steps[3].locator.locator_value == "详情"
    assert "with page.expect_popup() as page1_info:" in script
    assert "page1 = page1_info.value" in script


def test_standalone_switch_page_keeps_the_script_valid():
    """没有触发点击可归属的新标签页：脚本里只留注释，不生成会 NameError 的行，也不静默丢。"""
    script, parsed = _record([Action("switch_page")])
    assert parsed.warnings == []
    assert parsed.steps == []
    assert "pass" in script
    notes = unsupported_notes([Action("switch_page")])
    assert len(notes) == 1
    assert "新标签页" in notes[0]
    assert unsupported_notes([Action("goto", url="https://example.com")]) == []


@pytest.mark.parametrize(
    ("case_name", "expected"),
    [
        ("登录流程", "test_recorded"),
        ("Login flow", "test_Login_flow"),
        ("用例-2 登录", "test_2"),
        ("", "test_recorded"),
        ("123", "test_123"),
    ],
)
def test_func_name_is_ascii_safe(case_name, expected):
    """用例名（中文常见）要变成合法且稳定的函数名。"""
    assert func_name(case_name) == expected


def test_action_from_payload_builds_and_rejects():
    """bridge 上报的 JSON 走同一条构造路径；坏数据抛错由会话层记 warning。"""
    action = action_from_payload(
        {
            "action": "fill",
            "locator_kind": "placeholder",
            "locator_args": {"value": "请输入密码"},
            "value": "admin",
        }
    )
    assert action.locator.validation == 'internal:attr=[placeholder="请输入密码"i]'
    assert action.value == "admin"

    with pytest.raises(locators.LocatorError):
        action_from_payload({"action": "triple_click", "locator_kind": "id", "locator_args": {"value": "x"}})
    with pytest.raises(locators.LocatorError):
        action_from_payload({"action": "click"})
    with pytest.raises(locators.LocatorError):
        locators.build("magic", {"value": "x"})
    with pytest.raises(locators.LocatorError):
        locators.build("id", {"nth": 1})

    # 勾选状态必须由 bridge 明说：缺省当「勾上」在 checkbox 上正好一半概率反向
    with pytest.raises(locators.LocatorError):
        action_from_payload({"action": "set_checked", "locator_kind": "id", "locator_args": {"value": "x"}})
    toggled = action_from_payload(
        {"action": "set_checked", "locator_kind": "id", "locator_args": {"value": "x"}, "value": "off"}
    )
    assert toggled.value == "false"
    # 渲染层只接受归一化后的两个值（直接构造 Action 是内部路径，同样不许含糊）
    with pytest.raises(locators.LocatorError):
        render_script("t", [Action("set_checked", locator=locators.build("id", {"value": "x"}))])
