"""录制器定位器契约：`kind` + 参数 → (脚本调用片段, 落库定位器, 校验选择器, 展示名)。

**为什么单独一个模块**：录制器在页面里选出来的候选定位器要同时满足三件事 ——

1. 生成进 pytest 脚本后能被 `codegen_parser` 认出来（否则就成了「录了但步骤里看不见」）；
2. 落库的 `(locator_type, locator_value)` **就是**执行时用的那对值 ——
   串一漂就是执行期恒不命中，而「脚本看着没问题」这种弱断言完全看不出来；
3. 展示给用户的元素名要能读懂。

`codegen_parser` 里那份是**反向**映射（脚本文本 → 类型/值），本模块是**正向**映射的唯一出处。
两边是否对齐不靠人工比对，靠 `tests/test_recorder_script.py` 的往返测试钉死：
`build()` → `render_script()` → `parse_codegen_script()` → 断言类型与值逐字相等。

**为什么有两个串**（`selector` 与 `validation`）：这两处口径本来就不同，硬合成一个必然错一处 ——

    role         落库 `button[name="登录"i]`（`ui_runner._build_locator` 会替它补 `role=` 前缀），
                 校验要 `role=button[name="登录"i]`（`page.locator()` 直接吃）
    placeholder  落库 `请输入`（裸文本），校验要 `internal:attr=[placeholder="请输入"i]`
    text         落库 `总览`（裸文本），校验要 `text=总览`
    css / xpath / testid / id / name  两者相同

`selector` 由「零件 + 可落既有类型的单段形态」推出，规则与 `codegen_parser._Sel.to_locator()` 一致；
`validation` 一律是整条链用 `" >> "` 拼起来的引擎串（出现链式下标时两者自然相同）。

选择器串的字面量规则（`json.dumps(..., ensure_ascii=False)`）与 `codegen_parser._q` 必须一致：
中文不能被转成 ``\\uXXXX``，否则匹配不到；这条同样由往返测试兜住。
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass
from typing import Any, Mapping

# 落 Element.locator_type 的词表（与 codegen_parser 的取值同域）
TYPE_CSS = "css"
TYPE_XPATH = "xpath"
TYPE_ROLE = "role"
TYPE_TEXT = "text"
TYPE_PLACEHOLDER = "placeholder"
TYPE_PLAYWRIGHT = "playwright"

# `#id` 简写只在这种 id 上成立。`a.b` / `1x` 这类 id 走属性选择器，否则生成的串语法都不合法。
_CSS_IDENT = re.compile(r"^[A-Za-z_][A-Za-z0-9_-]*$")


class LocatorError(ValueError):
    """定位器参数不合法（缺参数 / 类型不对）——录制进程上报的数据有问题，不是用户输入问题。"""


@dataclass(frozen=True)
class LocatorSpec:
    """一个可落库、可执行、可校验、可展示的定位器。

    `call` 是**不带接收者**的方法调用片段（`locator('#user')`、`get_by_role("button", name="登录")`）：
    接收者由脚本渲染层给（新标签页出现后可能从 `page` 变成 `page1`）。
    """

    kind: str
    call: str
    # 落库值（Element.locator_value）：与解析同一段脚本得到的结果逐字相同
    selector: str
    element_type: str
    name: str
    # 校验/执行用的引擎串：录制时拿它做唯一性校验，执行时 `page.locator()` 也直接吃
    validation: str

    @property
    def key(self) -> tuple[str, str]:
        """去重键：与 `ParsedLocator.key` 同义（同类型同值 = 同一个元素）。"""
        return (self.element_type, self.selector)


def _quote(text: str) -> str:
    """Python 字面量 / 选择器串里的字符串字面量。规则与 `codegen_parser._q` 必须一致。"""
    return json.dumps(text, ensure_ascii=False)


def _css_string(value: str) -> str:
    """CSS 属性选择器里的字符串：只转义 `\\` 与 `"`。"""
    return '"' + value.replace("\\", "\\\\").replace('"', '\\"') + '"'


def _flag(exact: bool) -> str:
    """`get_by_*` 的大小写标志后缀：`exact=True` → 全串大小写敏感（s），否则忽略大小写（i）。"""
    return "s" if exact else "i"


def _exact_kw(exact: bool) -> str:
    """只在与默认值不同（exact=True）时才写进脚本 —— 与 codegen 生成的形态一致。"""
    return ", exact=True" if exact else ""


def _arg(args: Mapping[str, Any], name: str) -> str:
    value = args.get(name)
    if not isinstance(value, str) or not value:
        raise LocatorError(f"定位器缺少字符串参数 {name}")
    return value


def _assemble(
    kind: str,
    call: str,
    parts: list[str],
    name: str,
    simple: tuple[str, str] | None = None,
) -> LocatorSpec:
    """按 `codegen_parser._Sel` 的规则拼成契约对象。

    `simple` 是「能落到既有类型的那份单段形态」（类型 + 落库值）；给了它且只有一段时，
    落库就用它，否则落 `playwright` + `" >> "` 链。
    """
    if simple is not None and len(parts) == 1:
        element_type, selector = simple
    else:
        element_type, selector = TYPE_PLAYWRIGHT, " >> ".join(parts)
    return LocatorSpec(
        kind=kind,
        call=call,
        selector=selector,
        element_type=element_type,
        name=name,
        validation=" >> ".join(parts),
    )


def _with_nth(spec: LocatorSpec, nth: Any) -> LocatorSpec:
    """链式下标：`.nth(k)`。

    一旦链式出现就不再是「单段」：类型变 `playwright`、值变 `a >> b` 形态
    （见 `codegen_parser._Sel.to_locator`），否则落库值与脚本对不上。
    链式后两个串自然相同 —— `role=` 这类引擎前缀本来就在整条链里。
    """
    if nth is None:
        return spec
    if not isinstance(nth, int) or isinstance(nth, bool) or nth < 0:
        raise LocatorError(f"nth 必须是非负整数，收到 {nth!r}")
    chained = f"{spec.validation} >> nth={nth}"
    return LocatorSpec(
        kind=spec.kind,
        call=f"{spec.call}.nth({nth})",
        selector=chained,
        element_type=TYPE_PLAYWRIGHT,
        name=spec.name,
        validation=chained,
    )


def build(kind: str, args: Mapping[str, Any] | None = None) -> LocatorSpec:
    """把录制进程上报的定位器候选变成契约对象。

    `kind` 取值与候选优先级一致：`testid` / `id` / `name` / `role` / `label` /
    `placeholder` / `text` / `css`。任何 kind 都可以带 `nth` 做下标消歧。

    `name` 不是随便起的好听名，而是**必须**与 `codegen_parser` 给同一条脚本行算出的
    label 逐字相同：录制面板上显示的元素名，和停止后落库、进步骤里看到的名字是同一个东西，
    差一个字用户就会看到名字在「停止」那一刻凭空变了一次。css 系的 label 就是选择器串本身。
    """
    args = dict(args or {})
    exact = bool(args.get("exact"))

    if kind == "testid":
        value = _arg(args, "value")
        raw = f"[data-testid={_css_string(value)}]"
        spec = _assemble(kind, f"locator({_quote(raw)})", [raw], raw, (TYPE_CSS, raw))
    elif kind == "id":
        value = _arg(args, "value")
        raw = f"#{value}" if _CSS_IDENT.match(value) else f"[id={_css_string(value)}]"
        spec = _assemble(kind, f"locator({_quote(raw)})", [raw], raw, (TYPE_CSS, raw))
    elif kind == "name":
        value = _arg(args, "value")
        raw = f"[name={_css_string(value)}]"
        spec = _assemble(kind, f"locator({_quote(raw)})", [raw], raw, (TYPE_CSS, raw))
    elif kind == "role":
        role = _arg(args, "role")
        label = args.get("name")
        if isinstance(label, str) and label:
            clause = f"{role}[name={_quote(label)}{_flag(exact)}]"
            call = f"get_by_role({_quote(role)}, name={_quote(label)}{_exact_kw(exact)})"
            spec = _assemble(kind, call, [f"role={clause}"], f"{label}（{role}）", (TYPE_ROLE, clause))
        else:
            spec = _assemble(kind, f"get_by_role({_quote(role)})", [f"role={role}"], f"{role} 元素", (TYPE_ROLE, role))
    elif kind == "label":
        value = _arg(args, "value")
        # get_by_label 在解析侧落 playwright + internal:label，没有对应的既有类型
        part = f"internal:label={_quote(value)}{_flag(exact)}"
        call = f"get_by_label({_quote(value)}{_exact_kw(exact)})"
        spec = _assemble(kind, call, [part], f"标签 {value}")
    elif kind == "placeholder":
        value = _arg(args, "value")
        part = f"internal:attr=[placeholder={_quote(value)}{_flag(exact)}]"
        call = f"get_by_placeholder({_quote(value)}{_exact_kw(exact)})"
        spec = _assemble(kind, call, [part], f"占位符 {value}", (TYPE_PLACEHOLDER, value))
    elif kind == "text":
        value = _arg(args, "value")
        if exact:
            # text= 引擎带引号是「全串」、不带引号是「子串」，只有子串形态能落到既有的 text 类型
            spec = _assemble(
                kind,
                f"get_by_text({_quote(value)}, exact=True)",
                [f"text={_quote(value)}"],
                f"文本 {value}",
            )
        else:
            spec = _assemble(kind, f"get_by_text({_quote(value)})", [f"text={value}"], f"文本 {value}", (TYPE_TEXT, value))
    elif kind == "css":
        value = _arg(args, "value")
        element_type = TYPE_XPATH if value.startswith(("//", "xpath=", "(//")) else TYPE_CSS
        spec = _assemble(kind, f"locator({_quote(value)})", [value], value, (element_type, value))
    else:
        raise LocatorError(f"未识别的定位器类型 {kind!r}")

    return _with_nth(spec, args.get("nth"))
