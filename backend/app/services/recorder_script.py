"""录制动作 → pytest 脚本文本（纯函数：不碰浏览器、不碰网络、不碰数据库）。

脚本在后端生成而非录制进程边操作边生成：脚本要被 `codegen_parser` 反向解析（同一套契约、往返测试钉死）；
动作是事实、脚本是派生物，录制进程中途崩了也能用已收到的动作出脚本。

动作词表与 `codegen_parser` 的解析能力严格同域（多一个写法就是"录了但步骤里看不见"）。
跑不到的写法不静默丢：脚本里留注释，`unsupported_notes()` 回一条 warning。
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass, replace
from typing import Any, Mapping, Sequence

from app.services.recorder_locators import LocatorError, LocatorSpec, build

# 动作 → 脚本方法名（需要字符串参数的写在第二项）。与 `codegen_parser._ELEMENT_ACTIONS` 一一对应。
_CALL_METHODS: dict[str, tuple[str, bool]] = {
    "click": ("click", False),
    "dblclick": ("dblclick", False),
    "fill": ("fill", True),
    "clear": ("clear", False),
    "hover": ("hover", False),
    "press": ("press", True),
    "select_option": ("select_option", True),
}

# 不是方法调用的动作：`goto` 走 page.goto；`switch_page` 靠新标签页包装产生步骤；
# `set_checked` 在 check/uncheck 之间选一个（两者在解析侧都落到 set_checked）。
# `scroll` 两形态：带元素走 `locator.scroll_into_view_if_needed()`、不带元素走 `page.mouse.wheel()`。
_NOT_CALL_ACTIONS = frozenset({"goto", "switch_page", "set_checked", "scroll"})

# 勾选类动作的目标状态：bridge 必须明说是勾上还是取消，缺了就报错 ——
# 靠猜（缺省当作「勾上」）在 checkbox 上正好有一半概率生成一条反向的步骤。
_TOGGLE_TRUE = frozenset({"true", "1", "on", "yes", "checked"})
_TOGGLE_FALSE = frozenset({"false", "0", "off", "no", "unchecked"})

# 可以不带定位器的动作：`scroll` 不带元素时是整页滚轮（`page.mouse.wheel`）。
# 其余 `_NOT_CALL_ACTIONS`（goto/switch_page）本就没有定位器概念。
_OPTIONAL_LOCATOR = frozenset({"scroll"})

SUPPORTED_ACTIONS = frozenset({*_NOT_CALL_ACTIONS, *_CALL_METHODS})
_SCRIPT_HEADER = "from playwright.sync_api import Page, expect"


@dataclass
class Action:
    """一条录制动作。

    `switch_page` 是标记动作（脚本里由新标签页包装产生步骤），不需要定位器。

    `set_checked` 的 `value` 是归一化后的目标状态（`"true"` / `"false"`）：归一在
    `action_from_payload` 一处完成，渲染层只接受这两个值。
    """

    action: str
    locator: LocatorSpec | None = None
    value: str = ""
    url: str = ""
    # 这条动作触发了新标签页：脚本要把它包进 `with page.expect_popup()`
    popup_after: bool = False


def _toggle_value(raw: Any) -> str:
    """勾选目标状态归一化：解析侧固定回 `"true"` / `"false"` 两个值。"""
    text = str(raw or "").strip().lower()
    if text in _TOGGLE_TRUE:
        return "true"
    if text in _TOGGLE_FALSE:
        return "false"
    raise LocatorError(f"勾选动作缺少目标状态（收到 {raw!r}）")


def _scroll_deltas(raw: Any) -> tuple[int, int]:
    """滚动增量 `"dx,dy"` → (dx, dy) 像素。解析不了就回 (0, 0)（不滚，不抛）。

    不抛是刻意的：滚动的像素数不是「对不对」的问题，脏值当作没滚一格比让整条
    录制结果因为一个坏数字作废更合用；真正要钉死的是动作本身被记下来。
    """
    text = str(raw or "").strip()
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


def action_from_payload(payload: Mapping[str, Any]) -> Action:
    """录制进程上报的 JSON → `Action`。缺参数一律抛 `LocatorError`，由会话层记 warning。"""
    action = str(payload.get("action") or "").strip()
    if action not in SUPPORTED_ACTIONS:
        raise LocatorError(f"未识别的录制动作 {action!r}")

    kind = payload.get("locator_kind")
    locator: LocatorSpec | None = None
    if kind:
        args = payload.get("locator_args")
        locator = build(str(kind), args if isinstance(args, Mapping) else None)

    if action not in _NOT_CALL_ACTIONS and locator is None:
        raise LocatorError(f"{action} 动作缺少定位器")

    raw_value = payload.get("value")
    value = _toggle_value(raw_value) if action == "set_checked" else str(raw_value or "")
    url = payload.get("url")
    return Action(
        action=action,
        locator=locator,
        value=value,
        url=str(url) if isinstance(url, str) else "",
        popup_after=bool(payload.get("popup_after")),
    )


def unsupported_notes(actions: Sequence[Action]) -> list[str]:
    """脚本里只能留注释、没法变成步骤的情况，回给用户一条说明（不静默丢）。"""
    if any(a.action == "switch_page" for a in actions):
        return [
            "录制期间打开了新标签页，但找不到触发它的那步点击："
            "脚本里后续步骤仍按原页面书写，请在步骤里核对窗口切换"
        ]
    return []


def _quote(text: str) -> str:
    """与 `codegen_parser._q` 同一规则：中文不能变成 `\\uXXXX`。"""
    return json.dumps(text, ensure_ascii=False)


def func_name(name: str) -> str:
    """用例名 → pytest 函数名。

    中文用例名走不了函数名（PEP 3131 虽然允许，但脚本要给人看、给工具链吃），
    所以只保留 ASCII 标识符字符；一个都不剩就退回 `test_recorded`。
    """
    stem = re.sub(r"[^0-9A-Za-z_]+", "_", name or "").strip("_")
    stem = re.sub(r"_+", "_", stem)
    if not stem:
        return "test_recorded"
    return f"test_{stem}"[:96]


def _merge_consecutive_fills(actions: Sequence[Action]) -> list[Action]:
    """同元素连续输入合并成一步，取最终值。

    录入侧已经按元素去抖过一次，这里是兜底：合并成一步才符合用户在步骤里的预期
    （没人想要「输入 a」「输入 ad」「输入 adm」）。中间隔了别的动作就不合并。
    """
    merged: list[Action] = []
    for action in actions:
        previous = merged[-1] if merged else None
        if (
            previous is not None
            and action.action == "fill"
            and previous.action == "fill"
            and action.locator is not None
            and previous.locator is not None
            and action.locator.key == previous.locator.key
        ):
            merged[-1] = replace(
                previous, value=action.value, popup_after=action.popup_after or previous.popup_after
            )
            continue
        merged.append(action)
    return merged


def _call_line(action: Action, page_var: str) -> str:
    """一条元素级动作 → 脚本代码行（断言性质：不合法就抛，不生成坏脚本）。"""
    locator = action.locator
    if locator is None:
        raise LocatorError(f"{action.action} 动作缺少定位器")

    if action.action == "set_checked":
        # 勾选与取消勾选在解析侧都落到 set_checked，值分别是 "true" / "false"
        if action.value not in {"true", "false"}:
            raise LocatorError(f"勾选动作缺少目标状态（收到 {action.value!r}）")
        method = "uncheck" if action.value == "false" else "check"
        return f"{page_var}.{locator.call}.{method}()"

    spec = _CALL_METHODS.get(action.action)
    if spec is None:
        raise LocatorError(f"{action.action} 不是元素级动作")
    method, needs_value = spec
    if needs_value:
        return f"{page_var}.{locator.call}.{method}({_quote(action.value)})"
    return f"{page_var}.{locator.call}.{method}()"


def render_script(name: str, actions: Sequence[Action]) -> str:
    """动作序列 → `--target=python-pytest` 同形的脚本文本。

    新标签页用 codegen 的写法表达（`with page.expect_popup()` + `page1 = page1_info.value`）：
    这是 `codegen_parser` 唯一能翻出「切换到新页面」步骤的形态，也是 Playwright 真能跑的写法。
    """
    body: list[str] = []
    page_var = "page"
    popup_seq = 0

    for action in _merge_consecutive_fills(actions):
        if action.action == "goto":
            body.append(f"{page_var}.goto({_quote(action.url or action.value)})")
            continue
        if action.action == "switch_page":
            # 没有触发点击可归属：脚本里只能留注释（见 unsupported_notes 给用户的说明）
            body.append("# 打开了新标签页，但找不到触发它的那步点击：以下步骤仍按原页面书写")
            continue
        if action.action == "scroll":
            # 两形态：带元素滚到元素可见（scroll_into_view_if_needed），不带元素是整页滚轮。
            # value 形如 "dx,dy"（像素），缺省当作不滚（0,0）—— 解析侧按同一口径读回。
            if action.locator is not None:
                body.append(f"{page_var}.{action.locator.call}.scroll_into_view_if_needed()")
            else:
                dx, dy = _scroll_deltas(action.value)
                body.append(f"{page_var}.mouse.wheel({dx}, {dy})")
            continue
        line = _call_line(action, page_var)
        if not action.popup_after:
            body.append(line)
            continue

        popup_seq += 1
        alias = f"page{popup_seq}_info"
        body.append(f"with {page_var}.expect_popup() as {alias}:")
        body.append(f"    {line}")
        body.append(f"page{popup_seq} = {alias}.value")
        page_var = f"page{popup_seq}"

    # 只有注释的函数体是语法错误（`def f():` 后面必须有一条语句）
    if not body or all(line.lstrip().startswith("#") for line in body):
        body.append("pass")

    lines = [_SCRIPT_HEADER, "", "", f"def {func_name(name)}(page: Page) -> None:"]
    lines.extend(f"    {line}" if line else "" for line in body)
    return "\n".join(lines) + "\n"
