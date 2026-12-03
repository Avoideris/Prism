"""Playwright codegen 脚本 → UI 步骤 + 元素定位器。

`browser_recorder` 只把 codegen 的 pytest 脚本落进 `TestCase.script_source`，ui_steps 写死 `"[]"`。
本模块把脚本翻成结构化步骤，让录制结果可读、可改、可单步重跑。

用 ast 而非正则：codegen 定位器链式调用、参数带引号/中文/转义，正则易漏易误伤；
ast.parse 只做语法分析、不执行代码。

定位器落地：codegen 用 `get_by_role` 那套 API，本平台 Element 表只存「类型+值」。
单段且能落既有类型的落既有类型（role/placeholder/text/css/xpath），带链式修饰的统一走
`playwright` 原样串。名字里的 i/s 后缀是大小写标志（exact=False→i，exact=True→s）。

没法翻的照实报 warning（iframe、文件上传、鼠标坐标等），不静默丢；原文仍在 script_source。
"""
from __future__ import annotations

import ast
import json
from dataclasses import dataclass, field

# ==================== 输出结构 ====================


@dataclass
class ParsedLocator:
    """一个可落库的元素定位器。"""

    locator_type: str
    locator_value: str
    name: str

    @property
    def key(self) -> tuple[str, str]:
        """去重键：同类型同值就是同一个元素，不重复建。"""
        return (self.locator_type, self.locator_value)


@dataclass
class ParsedStep:
    action: str
    value: str = ""
    title: str = ""
    locator: ParsedLocator | None = None


@dataclass
class ParseResult:
    steps: list[ParsedStep] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)

    def locators(self) -> list[ParsedLocator]:
        """按出现顺序去重的定位器清单。"""
        seen: dict[tuple[str, str], ParsedLocator] = {}
        for step in self.steps:
            if step.locator and step.locator.key not in seen:
                seen[step.locator.key] = step.locator
        return list(seen.values())


class _Unsupported(Exception):
    """这一行翻不了 —— 上层记一条 warning 并跳过，不中断整份脚本。"""


# ==================== 选择器串 ====================


def _q(text: str) -> str:
    """把文本包成 Playwright 选择器里的字符串字面量。

    用 json.dumps 而不是手写引号：转义规则（`"` 与 `\\`）跟选择器串一致，
    且 ensure_ascii=False 才不会把中文变成 \\uXXXX（变了就匹配不到）。
    """
    return json.dumps(text, ensure_ascii=False)


@dataclass
class _Sel:
    """解析中间态：选择器串的分段 + 展示名 + 可落到既有类型的单段形态。"""

    parts: list[str]
    label: str
    # (locator_type, locator_value)：仅当整条链只有一段、且该段能用既有类型表达时有值
    simple: tuple[str, str] | None = None

    def chain(self, part: str, label: str = "") -> "_Sel":
        """追加一段修饰（nth / filter / 嵌套定位）—— 一旦追加就不再是 simple。"""
        return _Sel(parts=[*self.parts, part], label=label or self.label, simple=None)

    def to_locator(self) -> ParsedLocator:
        if self.simple and len(self.parts) == 1:
            loc_type, loc_value = self.simple
        else:
            loc_type, loc_value = "playwright", " >> ".join(self.parts)
        return ParsedLocator(
            locator_type=loc_type,
            locator_value=loc_value[:1024],
            name=(self.label or loc_value)[:128],
        )


def _const(node: ast.AST) -> str | int | float | bool | None:
    return node.value if isinstance(node, ast.Constant) else None


def _const_str(node: ast.AST) -> str | None:
    value = _const(node)
    return value if isinstance(value, str) else None


def _kw(call: ast.Call, name: str) -> ast.AST | None:
    return next((k.value for k in call.keywords if k.arg == name), None)


def _flag(call: ast.Call) -> str:
    """`exact=True` → 大小写敏感全串匹配（s），否则忽略大小写（i）。

    这是 `get_by_*` 的默认语义：exact=False 时忽略大小写并掐掉首尾空白。
    """
    return "s" if _const(_kw(call, "exact") or ast.Constant(False)) is True else "i"


def _first_arg_str(call: ast.Call, method: str) -> str:
    text = _const_str(call.args[0]) if call.args else None
    if text is None:
        raise _Unsupported(f"{method}() 的参数不是字符串常量")
    return text


# 正则元字符：`re.compile()` 里出现任何一个，就说明那是真正则、不是普通文本。
_RE_META = set(".^$*+?{}[]\\|()")


def _expected_text(node: ast.AST, method: str) -> str:
    """取断言的期望值。

    codegen 对 `to_have_title` / `to_have_url` **默认**生成
    `re.compile("Prism")` 而不是裸字符串，所以必须拆开 `re.compile(...)`，
    否则最常见的两条断言全被判成「不是字符串常量」白丢。

    但只在里头是**纯文本**时才收：本平台的 expect_url/expect_title 走的是
    `re.compile(re.escape(value))`（包含匹配），把真正则塞进去会被转义成字面量、
    永远匹配不上 —— 那比报一条 warning 糟得多。
    """
    if (
        isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and node.func.attr == "compile"
        and node.args
    ):
        pattern = _const_str(node.args[0])
        if pattern is None:
            raise _Unsupported(f"{method}() 的 re.compile 参数不是字符串常量")
        if set(pattern) & _RE_META:
            raise _Unsupported(f"{method}() 用的是正则（{pattern}），本平台断言只支持纯文本包含")
        return pattern
    text = _const_str(node)
    if text is None:
        raise _Unsupported(f"{method}() 的期望值不是字符串常量")
    return text


# ==================== 定位器解析 ====================


def _is_page(node: ast.AST, page_names: set[str]) -> bool:
    return isinstance(node, ast.Name) and node.id in page_names


def _sel_of(node: ast.AST, page_names: set[str]) -> _Sel:
    """把一个定位器表达式翻成 _Sel。翻不了就抛 _Unsupported。"""
    # .first / .last —— 属性访问，不是调用
    if isinstance(node, ast.Attribute) and node.attr in {"first", "last"}:
        base = _sel_of(node.value, page_names)
        return base.chain("nth=0" if node.attr == "first" else "nth=-1")

    if not isinstance(node, ast.Call) or not isinstance(node.func, ast.Attribute):
        raise _Unsupported("不是可识别的定位器表达式")

    method = node.func.attr
    recv = node.func.value
    on_page = _is_page(recv, page_names)

    if method == "get_by_role":
        role = _first_arg_str(node, method)
        name_node = _kw(node, "name")
        name = _const_str(name_node) if name_node is not None else None
        if name is None:
            clause, label = role, f"{role} 元素"
        else:
            clause, label = f"{role}[name={_q(name)}{_flag(node)}]", f"{name}（{role}）"
        sel = _Sel(parts=[f"role={clause}"], label=label, simple=("role", clause))
    elif method == "get_by_placeholder":
        text = _first_arg_str(node, method)
        sel = _Sel(
            parts=[f"internal:attr=[placeholder={_q(text)}{_flag(node)}]"],
            label=f"占位符 {text}",
            simple=("placeholder", text),
        )
    elif method == "get_by_text":
        text = _first_arg_str(node, method)
        # text= 引擎带引号是「全串忽略大小写」，不带引号是「子串」。
        # get_by_text 的 exact=True/False 正好对上这两种。
        exact = _flag(node) == "s"
        sel = _Sel(
            parts=[f"text={_q(text)}" if exact else f"text={text}"],
            label=f"文本 {text}",
            simple=None if exact else ("text", text),
        )
    elif method == "get_by_label":
        text = _first_arg_str(node, method)
        sel = _Sel(parts=[f"internal:label={_q(text)}{_flag(node)}"], label=f"标签 {text}")
    elif method == "get_by_title":
        text = _first_arg_str(node, method)
        sel = _Sel(parts=[f"internal:attr=[title={_q(text)}{_flag(node)}]"], label=f"标题 {text}")
    elif method == "get_by_alt_text":
        text = _first_arg_str(node, method)
        sel = _Sel(parts=[f"internal:attr=[alt={_q(text)}{_flag(node)}]"], label=f"图片 {text}")
    elif method == "get_by_test_id":
        text = _first_arg_str(node, method)
        # testid 一律大小写敏感全串（Playwright 自己也是 s）
        sel = _Sel(parts=[f"internal:testid=[data-testid={_q(text)}s]"], label=f"testid {text}")
    elif method == "locator":
        raw = _first_arg_str(node, method)
        kind = "xpath" if raw.startswith(("//", "xpath=", "(//")) else "css"
        sel = _Sel(parts=[raw], label=raw, simple=(kind, raw))
    elif method == "nth":
        index = _const(node.args[0]) if node.args else None
        if not isinstance(index, int):
            raise _Unsupported("nth() 的下标不是整数常量")
        return _sel_of(recv, page_names).chain(f"nth={index}")
    elif method == "filter":
        has_text = _const_str(_kw(node, "has_text") or ast.Constant(None))
        if has_text is None:
            raise _Unsupported("filter() 只支持 has_text=字符串")
        base = _sel_of(recv, page_names)
        return base.chain(f"internal:has-text={_q(has_text)}i", f"{base.label} · 含 {has_text}")
    elif method == "frame_locator":
        raise _Unsupported("iframe（frame_locator）暂无对应步骤动作")
    else:
        raise _Unsupported(f"未识别的定位方式 {method}()")

    # 定位器可以套在另一个定位器上：page.get_by_role(...).get_by_text(...)
    if on_page:
        return sel
    parent = _sel_of(recv, page_names)
    return _Sel(parts=[*parent.parts, *sel.parts], label=f"{parent.label} · {sel.label}")


# ==================== 动作解析 ====================

# 元素级动作 → (步骤 action, 取第几个参数当 value；None = 不取值)
_ELEMENT_ACTIONS: dict[str, tuple[str, int | None]] = {
    "click": ("click", None),
    "dblclick": ("dblclick", None),
    "fill": ("fill", 0),
    "type": ("fill", 0),
    "press_sequentially": ("fill", 0),
    "clear": ("clear", None),
    "hover": ("hover", None),
    "press": ("press", 0),
    "select_option": ("select_option", 0),
    "check": ("set_checked", None),
    "uncheck": ("set_checked", None),
    "focus": ("hover", None),
    "scroll_into_view_if_needed": ("scroll", None),
}

# expect(...).to_xxx() → 步骤 action
_EXPECT_ACTIONS: dict[str, tuple[str, bool]] = {
    "to_be_visible": ("expect_visible", False),
    "to_be_hidden": ("expect_hidden", False),
    "to_have_text": ("expect_text", True),
    "to_contain_text": ("expect_text_contains", True),
    "to_have_value": ("expect_value", True),
    "to_be_enabled": ("expect_enabled", False),
    "to_be_disabled": ("expect_disabled", False),
    "to_be_checked": ("expect_checked", False),
    "to_have_url": ("expect_url", True),
    "to_have_title": ("expect_title", True),
}

# 动作中文名：直接当步骤标题，让「步骤」页签一眼能读
_ACTION_LABEL = {
    "goto": "打开页面",
    "click": "点击",
    "dblclick": "双击",
    "fill": "输入",
    "clear": "清空",
    "hover": "悬停",
    "press": "按键",
    "select_option": "下拉选择",
    "set_checked": "勾选",
    "scroll": "滚动",
    "wait": "等待",
    "screenshot": "截图",
    "switch_page": "切换到新页面",
    "expect_visible": "断言可见",
    "expect_hidden": "断言隐藏",
    "expect_text": "断言文本相等",
    "expect_text_contains": "断言文本包含",
    "expect_value": "断言输入值",
    "expect_url": "断言 URL",
    "expect_title": "断言标题",
    "expect_enabled": "断言已启用",
    "expect_disabled": "断言已禁用",
    "expect_checked": "断言已选中",
}

# 骨架语句：codegen 生成的浏览器/上下文管理，跟用户操作无关，静默跳过
_SKIP_METHODS = {
    "close",
    "wait_for_load_state",
    "set_default_timeout",
    "set_default_navigation_timeout",
    "set_viewport_size",
    "new_page",
    "new_context",
    "launch",
    "start",
    "stop",
    "once",
    "on",
}


def step_title(action: str, locator_name: str | None = None, value: str = "") -> str:
    """步骤标题：解析结果与实时录制面板共用同一份标签表。

    面板要显示「点击「登录」」，生成步骤后也得是同一句；各写一份必然迟早对不上，
    所以公开这一个入口给录制侧调用。
    """
    label = _ACTION_LABEL.get(action, action)
    if locator_name:
        return f"{label}「{locator_name}」"[:128]
    return f"{label} {value}".strip()[:128]


def _title(action: str, locator: ParsedLocator | None, value: str) -> str:
    return step_title(action, locator.name if locator is not None else None, value)


def _make_step(action: str, locator: ParsedLocator | None = None, value: str = "") -> ParsedStep:
    return ParsedStep(action=action, value=value, locator=locator, title=_title(action, locator, value))


def _step_from_call(call: ast.Call, page_names: set[str]) -> ParsedStep | None:
    """一条表达式语句 → 一个步骤。返回 None 表示这行是骨架、应静默跳过。"""
    if not isinstance(call.func, ast.Attribute):
        raise _Unsupported("不是方法调用")
    method = call.func.attr
    recv = call.func.value

    # ---- expect(...) 断言 ----
    if (
        isinstance(recv, ast.Call)
        and isinstance(recv.func, ast.Name)
        and recv.func.id == "expect"
        and recv.args
    ):
        spec = _EXPECT_ACTIONS.get(method)
        if not spec:
            raise _Unsupported(f"未识别的断言 {method}()")
        action, needs_value = spec
        target = recv.args[0]
        value = ""
        if needs_value:
            if not call.args:
                raise _Unsupported(f"{method}() 缺少期望值")
            value = _expected_text(call.args[0], method)
        if action in {"expect_url", "expect_title"}:
            return _make_step(action, None, value)
        return _make_step(action, _sel_of(target, page_names).to_locator(), value)

    # ---- 页面级动作 ----
    if _is_page(recv, page_names):
        if method == "goto":
            return _make_step("goto", None, _first_arg_str(call, method))
        if method == "wait_for_timeout":
            ms = _const(call.args[0]) if call.args else None
            return _make_step("wait", None, str(int(ms)) if isinstance(ms, (int, float)) else "0")
        if method == "screenshot":
            return _make_step("screenshot")
        if method in _SKIP_METHODS:
            return None
        if method in _ELEMENT_ACTIONS:
            # page.click("selector") 这种老式写法：选择器在第一个参数上
            selector = _const_str(call.args[0]) if call.args else None
            if selector is None:
                raise _Unsupported(f"page.{method}() 缺少选择器参数")
            kind = "xpath" if selector.startswith(("//", "xpath=", "(//")) else "css"
            locator = ParsedLocator(kind, selector[:1024], selector[:128])
            action, value_at = _ELEMENT_ACTIONS[method]
            value = ""
            if value_at is not None and len(call.args) > value_at + 1:
                value = str(_const(call.args[value_at + 1]) or "")
            return _make_step(action, locator, value)
        raise _Unsupported(f"未识别的页面动作 {method}()")

    # ---- page.keyboard.press("Enter") ----
    if isinstance(recv, ast.Attribute) and recv.attr == "keyboard" and _is_page(recv.value, page_names):
        if method == "press":
            return _make_step("press", None, _first_arg_str(call, method))
        raise _Unsupported(f"未识别的键盘动作 {method}()")

    if isinstance(recv, ast.Attribute) and recv.attr == "mouse" and _is_page(recv.value, page_names):
        if method == "wheel":
            # page.mouse.wheel(dx, dy) → 整页滚轮，value 记成 "dx,dy"（像素）
            dx = _const(call.args[0]) if call.args else 0
            dy = _const(call.args[1]) if len(call.args) > 1 else 0
            dx = int(dx) if isinstance(dx, (int, float)) and not isinstance(dx, bool) else 0
            dy = int(dy) if isinstance(dy, (int, float)) and not isinstance(dy, bool) else 0
            return _make_step("scroll", None, f"{dx},{dy}")
        raise _Unsupported("鼠标坐标操作暂无对应步骤动作")

    # ---- 元素级动作 ----
    if method in _SKIP_METHODS:
        return None
    spec = _ELEMENT_ACTIONS.get(method)
    if not spec:
        if method == "set_input_files":
            raise _Unsupported("文件上传（set_input_files）暂无对应步骤动作")
        raise _Unsupported(f"未识别的元素动作 {method}()")
    action, value_at = spec
    locator = _sel_of(recv, page_names).to_locator()
    value = ""
    if method == "check":
        value = "true"
    elif method == "uncheck":
        value = "false"
    elif value_at is not None:
        raw = _const(call.args[value_at]) if len(call.args) > value_at else None
        if raw is None and method == "select_option":
            # select_option(label="x") / select_option(value="x") 都收
            for key in ("label", "value", "index"):
                node = _kw(call, key)
                if node is not None:
                    raw = _const(node)
                    break
        if isinstance(raw, (list, tuple)):
            raw = ",".join(str(x) for x in raw)
        elif isinstance(raw, ast.AST):
            raw = None
        if raw is None and method in {"fill", "type", "press_sequentially", "press"}:
            raise _Unsupported(f"{method}() 的参数不是字符串常量")
        value = "" if raw is None else str(raw)
    return _make_step(action, locator, value)


# ==================== 顶层遍历 ====================


def _body_of(tree: ast.Module) -> list[ast.stmt]:
    """取出「真正的操作序列」所在的语句列表。

    `--target=python-pytest` 生成 `def test_xxx(page: Page)`，`--target=python`
    生成 `def run(playwright: Playwright)`；都取第一个函数体。取不到就退回模块顶层
    （手写脚本可能压根没包函数）。
    """
    funcs = [n for n in tree.body if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))]
    preferred = next((f for f in funcs if f.name.startswith("test")), None) or (funcs[0] if funcs else None)
    return preferred.body if preferred else tree.body


def parse_codegen_script(script: str) -> ParseResult:
    """Playwright codegen 脚本 → 步骤 + 定位器 + 未能翻译的行。

    任何一行翻不了都只记 warning、继续往下走：录制结果哪怕只翻出一半，也比一条步骤
    都没有强得多（原始脚本仍在 script_source 里，不会丢）。
    """
    result = ParseResult()
    script = (script or "").strip()
    if not script:
        return result
    try:
        tree = ast.parse(script)
    except SyntaxError as exc:
        result.warnings.append(f"录制脚本语法解析失败（第 {exc.lineno} 行）：{exc.msg}")
        return result

    lines = script.splitlines()

    def source_of(node: ast.AST) -> str:
        lineno = getattr(node, "lineno", 0)
        return lines[lineno - 1].strip() if 0 < lineno <= len(lines) else ""

    def warn(node: ast.AST, reason: str) -> None:
        result.warnings.append(f"第 {getattr(node, 'lineno', 0)} 行未转成步骤（{reason}）：{source_of(node)}")

    # page 系变量名：codegen 开新标签页时会 page1 = page1_info.value
    page_names = {"page"}

    def walk(statements: list[ast.stmt]) -> None:
        for stmt in statements:
            if isinstance(stmt, ast.Expr) and isinstance(stmt.value, ast.Call):
                try:
                    step = _step_from_call(stmt.value, page_names)
                except _Unsupported as exc:
                    warn(stmt, str(exc))
                    continue
                if step is not None:
                    result.steps.append(step)
                continue

            if isinstance(stmt, ast.With):
                # with page.expect_popup() as page1_info:  —— 内层才是用户的操作
                walk(stmt.body)
                for item in stmt.items:
                    call = item.context_expr
                    name = call.func.attr if isinstance(call, ast.Call) and isinstance(call.func, ast.Attribute) else ""
                    if name in {"expect_file_chooser", "expect_download"}:
                        warn(stmt, "文件上传/下载暂无对应步骤动作")
                continue

            if isinstance(stmt, ast.Assign):
                target = stmt.targets[0] if stmt.targets else None
                value = stmt.value
                # page1 = page1_info.value → 后续操作都在新标签页上，补一步「切换到新页面」
                if (
                    isinstance(target, ast.Name)
                    and isinstance(value, ast.Attribute)
                    and value.attr == "value"
                ):
                    page_names.add(target.id)
                    result.steps.append(_make_step("switch_page"))
                    continue
                # page = context.new_page() 这类骨架赋值：记下名字，静默跳过
                if isinstance(target, ast.Name) and isinstance(value, ast.Call):
                    method = value.func.attr if isinstance(value.func, ast.Attribute) else ""
                    if method in _SKIP_METHODS or method.startswith("expect_"):
                        if method == "new_page":
                            page_names.add(target.id)
                        continue
                warn(stmt, "赋值语句")
                continue

            if isinstance(stmt, (ast.Import, ast.ImportFrom, ast.FunctionDef, ast.Pass)):
                continue
            if isinstance(stmt, ast.Expr) and isinstance(stmt.value, ast.Constant):
                continue  # docstring
            warn(stmt, type(stmt).__name__)

    walk(_body_of(tree))
    return result
