"""变量引用 ``${字段名}`` 与内置函数（Apifox 式动态值）。

锁住七件容易悄悄退化的事：

1. **内置函数的形态**：时间戳几位、uuid 长什么样、闭区间取不取到端点。断言形态而不是
   具体值（随机值没法断精确值），只有 md5/base64/urlencode 断精确值。
2. **渲染层保留未命中的字面量**：函数名写错、参数非法、缺括号都保持字面量。渲染层保留是
   为了让**调用点**能说出"是哪个名字写错了"；拦不拦是调用点的事（见第 6 条）。
3. **没配变量的项目照样能用内置函数**：`render_vars` 曾经写作
   ``if not text or not variables: return text``，那会让内置函数退化成"必须先建个变量才生效"。
4. **用户变量优先**：项目里真有个叫 ``timestamp`` 的变量时 ``${timestamp}`` 仍取用户那份，
   内置的那份得写 ``${$timestamp}``。加内置函数因此不会改掉既有项目的行为。
5. **接线**：清单来自注册表（不许前端/端点自己抄一份）；变量表来自
   `services/variables.load_project_variables`（执行引擎与调试端点必须同一个函数，
   否则就是"调试能替换、执行不替换"）；元素定位表达式必须渲染。
6. **未命中一律拒发**（§5.33）：接口调试与接口执行都在发请求**之前**判失败，
   断言/UI 步骤判该条失败；``\\${…}`` 转义是唯一的出口。这条的反面（把字面量发出去）
   会让真因彻底消失在被测系统的 4xx 里。
7. **一次请求内同一个写法只求值一次**（§5.34）：``${$uuid}`` 在 captcha 与 uuid 两个
   字段里得同值，``${$md5(${$timestampMs})}`` 摘的得是送出去那个毫秒。反面（各求一次）
   的症状全都落在被测系统身上——验证码对不上、验签失败——没人会想到是平台造的。
   作用域不许泄漏到下一个请求：参数化跑 N 行会拿到 N 个相同 uuid，撞唯一约束。
"""
from __future__ import annotations

import inspect
import re

import pytest

from app.runner.builtins import GROUP_ORDER, REGISTRY, apply_builtins, catalog
from app.runner.ui_runner import element_locator
from app.runner.varsub import find_unresolved, render_deep, render_vars, unresolved_error

UUID4 = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$")


def _b(call: str) -> str:
    """求值一个内置调用，如 ``_b("$randomInt(1,3)")``。"""
    out = apply_builtins("${%s}" % call)
    assert out is not None
    return out


# ==================== 1. 各函数的形态 ====================
def test_timestamp_is_ten_digits_and_ms_is_thirteen():
    assert re.fullmatch(r"\d{10}", _b("$timestamp")), _b("$timestamp")
    assert re.fullmatch(r"\d{13}", _b("$timestampMs")), _b("$timestampMs")


def test_datetime_and_date_and_time():
    assert re.fullmatch(r"\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}", _b("$datetime"))
    assert re.fullmatch(r"\d{4}/\d{2}/\d{2}", _b("$datetime(%Y/%m/%d)"))
    assert re.fullmatch(r"\d{4}-\d{2}-\d{2}", _b("$date"))
    assert re.fullmatch(r"\d{8}", _b("$date(0, %Y%m%d)"))
    assert re.fullmatch(r"\d{2}:\d{2}:\d{2}", _b("$time"))


def test_date_offset_shifts_by_days():
    """``$date(-1)`` 昨天、``$date(1)`` 明天——偏移量真的生效（相邻三天互不相同且有序）。"""
    from datetime import datetime, timedelta

    for offset in (-1, 0, 7):
        expect = (datetime.now() + timedelta(days=offset)).strftime("%Y-%m-%d")
        assert _b(f"$date({offset})") == expect


def test_uuid_shapes():
    assert UUID4.fullmatch(_b("$uuid")), _b("$uuid")
    assert re.fullmatch(r"[0-9a-f]{32}", _b("$uuidNoDash"))
    assert _b("$uuid") != _b("$uuid"), "两次取到同一个 uuid —— 没在每次替换时求值？"


def test_random_int_bounds():
    assert _b("$randomInt(5,5)") == "5", "闭区间取不到端点"
    for _ in range(30):
        assert 1 <= int(_b("$randomInt(1,3)")) <= 3
    assert 0 <= int(_b("$randomInt")) <= 9999, "无参默认区间"
    assert 0 <= int(_b("$randomInt(10)")) <= 10, "一个参数应视为上界"
    assert 1 <= int(_b("$randomInt(9,1)")) <= 9, "上下界写反了要自动换回来"


def test_random_float_digits():
    assert _b("$randomFloat(1,1,3)") == "1.000"
    assert re.fullmatch(r"0\.\d{2}", _b("$randomFloat")), _b("$randomFloat")
    assert re.fullmatch(r"\d\.\d{4}", _b("$randomFloat(0,9,4)"))


def test_random_string_length_and_alphabet():
    assert re.fullmatch(r"[a-z0-9]{8}", _b("$randomString"))
    assert len(_b("$randomString(32)")) == 32
    assert len(_b("$randomString(99999999)")) == 1024, "长度上限没兜住，手滑一下就吃内存"


def test_random_bool_and_pick():
    assert _b("$randomBool") in ("true", "false")
    assert _b("$randomPick(只有一个)") == "只有一个", "单候选必须恒定，否则这函数不可用"
    for _ in range(20):
        assert _b("$randomPick(甲,乙,丙)") in ("甲", "乙", "丙")


def test_random_name_phone_email():
    assert re.fullmatch(r"[一-龥]{2,3}", _b("$randomName")), _b("$randomName")
    assert re.fullmatch(r"1[3-9]\d{9}", _b("$randomPhone")), _b("$randomPhone")
    assert re.fullmatch(r"[a-z0-9]{8}@example\.com", _b("$randomEmail"))
    assert _b("$randomEmail(qq.com)").endswith("@qq.com")


def test_encode_functions_are_exact():
    """这三个有唯一正确答案，断精确值。"""
    assert _b("$md5(hello)") == "5d41402abc4b2a76b9719d911017c592"
    assert _b("$base64(hello)") == "aGVsbG8="
    assert _b("$urlencode(a b/c)") == "a%20b%2Fc"


def test_encode_keeps_commas_and_spaces_in_signature_text():
    """签名串里带逗号/空格是常态：整段原文进函数，不许按逗号切了再拼回去。

    ``raw_arg=True`` 就是为这条存在的。切参数的实现会把 ``a, b`` 变成 ``a,b``，
    摘要值随之不同 —— 而线上表现是"签名一直校验失败"，极难往这里想。
    """
    assert _b("$md5(a, b)") == _b("$md5(a, b)")
    import hashlib

    assert _b("$md5(a, b)") == hashlib.md5(b"a, b").hexdigest()
    assert _b('$md5(" x ")') == hashlib.md5(b" x ").hexdigest(), "成对引号内的空格该保留"


# ==================== 2. 两种壳 & 混排 ====================
@pytest.mark.parametrize("shell", ["${%s}", "{{%s}}"])
def test_both_shells_work(shell):
    """``${$fn}`` 与 ``{{$fn}}`` 都要吃：用户原话写的是 ${}，仓里历史写法是 {{}}。"""
    assert re.fullmatch(r"\d{10}", apply_builtins(shell % "$timestamp") or "")


def test_multiple_calls_in_one_text():
    out = apply_builtins("a=${$randomInt(7,7)}&b={{$randomInt(8,8)}}&c=${$randomInt(9,9)}")
    assert out == "a=7&b=8&c=9"


def test_text_without_dollar_is_untouched():
    assert apply_builtins("普通文本 {{var}} 没有美元符") == "普通文本 {{var}} 没有美元符"
    assert apply_builtins("") == ""
    assert apply_builtins(None) is None


# ==================== 3. 渲染层：未命中原样保留 ====================
@pytest.mark.parametrize(
    "text",
    [
        "${$randomInteger}",       # 函数名写错
        "${$randomInt(a,b)}",      # 参数不是数字
        "${$randomFloat(x)}",
        "${$md5}",                 # raw_arg 函数缺括号
        "${$base64}",
        "${$randomPick()}",        # 一个候选都没给
        "${$md5(a(b))}",           # 括号嵌套没实现
        "$timestamp",              # 少了外层壳，不是占位符
        "${timestamp}",            # 少了 $ 前缀 —— 这是用户变量的命名空间
    ],
)
def test_unmatched_stays_literal(text):
    """渲染层保留字面量，**不**在这里判错。

    保留是为了让调用点的报文能指名道姓（"是 ${$randomInteger} 没命中"）；换成空串或
    直接抛，报文就只剩"有东西没替换上"。真正的拒发在第 8 节。
    这一层还渲染录制脚本源码，JS 模板串里的 ``${x}`` 是合法源码，不能一律拒。
    """
    assert apply_builtins(text) == text


def test_unknown_names_do_not_break_neighbours():
    """一个写错的函数名不该连累同一段文本里写对的那些。"""
    out = apply_builtins("${$nope}-${$randomInt(4,4)}")
    assert out == "${$nope}-4"


# ==================== 4. 与用户变量的关系 ====================
def test_builtins_work_without_any_variables():
    """直接钉住 `not variables` 提前返回那个坑：没配变量的项目也必须能用内置函数。"""
    for variables in (None, {}):
        out = render_vars("t=${$randomInt(3,3)}", variables)
        assert out == "t=3", f"variables={variables!r} 时内置函数没生效"


def test_user_variable_wins_over_builtin_name():
    """项目里真有个叫 timestamp 的变量时，``${timestamp}`` 取用户那份。"""
    out = render_vars("${timestamp}|${$timestamp}", {"timestamp": "我的值"})
    assert out is not None
    mine, builtin = out.split("|")
    assert mine == "我的值", "用户变量被内置函数抢走了"
    assert re.fullmatch(r"\d{10}", builtin), "带 $ 前缀的那份该是内置时间戳"


def test_builtin_can_wrap_a_user_variable():
    """嵌套：``${$md5(${appSecret})}`` 先替换变量再摘要（两遍渲染的顺序就为这个）。"""
    import hashlib

    out = render_vars("${$md5(${appSecret})}", {"appSecret": "s3cr3t"})
    assert out == hashlib.md5(b"s3cr3t").hexdigest()


def test_unmatched_user_variable_stays_literal():
    """渲染层保留；发不发得出去由第 8 节的闸门决定。"""
    assert render_vars("${没这个变量}", {"uid": "42"}) == "${没这个变量}"


def test_render_deep_walks_containers_but_not_keys():
    """body / params 是容器：值要渲染，键刻意不渲染（``${}`` 出现在 key 上是笔误）。"""
    got = render_deep(
        {"uid": "${uid}", "nest": {"list": ["${uid}", 7, None]}, "${uid}": "x"},
        {"uid": "42"},
    )
    assert got == {"uid": "42", "nest": {"list": ["42", 7, None]}, "${uid}": "x"}


def test_render_deep_keeps_non_string_scalars():
    """数字/布尔/None 原样返回——转成字符串会把 JSON body 的类型改掉。"""
    assert render_deep([1, True, None, 1.5], {"a": "b"}) == [1, True, None, 1.5]


# ==================== 5. 清单（"有个地方显示具体调用"） ====================
def test_catalog_covers_every_registered_function():
    """清单必须与注册表一一对应：加了函数没进清单、清单写了却没实现，两种漂移都红。"""
    listed = {item["name"] for group in catalog() for item in group["items"]}
    assert listed == set(REGISTRY), f"清单与注册表不一致: {listed ^ set(REGISTRY)}"


def test_catalog_rows_are_all_displayable():
    for group in catalog():
        assert group["group"], "分组名为空"
        for item in group["items"]:
            for field in ("signature", "usage", "description"):
                assert item[field].strip(), f"{item['name']} 的 {field} 是空的，界面上会是一片空白"
            assert item["usage"].startswith("${$") and item["usage"].endswith("}"), item["usage"]
            assert item["example"] != "", f"{item['name']} 的示例求值失败了"


def test_catalog_usage_is_copy_pasteable():
    """清单里那条「调用写法」必须真能用——用户就是复制它去粘进参数框的。

    ``usage`` 与 ``example`` 都由同一份 ``example_args`` 生成，所以这条同时锁住
    "写法与示例出自同源"。写法求值后不等于自身，即说明它被真正执行了。
    """
    for group in catalog():
        for item in group["items"]:
            out = apply_builtins(item["usage"])
            assert out != item["usage"], f"{item['name']} 的写法 {item['usage']} 求值后原样返回"


def test_catalog_groups_are_ordered_and_known():
    groups = [g["group"] for g in catalog()]
    assert groups == [g for g in GROUP_ORDER if g in groups], f"分组顺序乱了: {groups}"
    assert set(groups) <= set(GROUP_ORDER), "有函数用了 GROUP_ORDER 之外的分组，界面会把它排到最后"


# ==================== 6. 元素定位表达式 ====================
def test_element_locator_renders_value():
    """洞一：``//tr[@data-id="${uid}"]`` 此前原样发给 Playwright，恒不命中。

    ``//`` 开头的 xpath 不加前缀（`_build_locator` 的既有口径），这里只关心值被替换了。
    """
    got = element_locator({"locator_type": "xpath", "locator_value": '//tr[@data-id="${uid}"]'}, {"uid": "42"})
    assert got == '//tr[@data-id="42"]', got
    # 不以 // 开头的 xpath 仍要带上 xpath= 前缀，渲染不该改变这个判定
    assert element_locator({"locator_type": "xpath", "locator_value": "(${p})[1]"}, {"p": "//a"}) == "xpath=(//a)[1]"


def test_element_locator_supports_builtins():
    got = element_locator(
        {"locator_type": "css", "locator_value": "#row-${$randomInt(6,6)}"}, {}
    )
    assert got == "#row-6", got


def test_element_locator_does_not_render_locator_type():
    """定位方式是受控枚举，不该被替换——渲染它只会造出一个不存在的定位器种类。"""
    got = element_locator(
        {"locator_type": "${evil}", "locator_value": "x"}, {"evil": "css"}
    )
    assert not got.startswith("css="), f"locator_type 被渲染了: {got}"


def test_element_locator_tolerates_missing_element():
    assert element_locator(None, {"a": "b"}) == ""
    assert element_locator({}, None) == ""


# ==================== 7. 接线 ====================
def test_ui_runner_has_no_direct_build_locator_calls():
    """步骤、断言、内联选择器三条路都必须先渲染变量再编译定位器。

    留一处直连 `_build_locator` 就等于“步骤里的 ${} 生效、断言里的不生效”——
    而两处代码离得很远，人工 review 极易漏掉。

    改成逐个函数校而不是数次数：数次数的写法在新增一个合法渲染器（inline_locator）时
    会误报，而把预期值从 2 改成 3 又会把门槛降成一句空话（任何新增直连都能
    拿它充数）。现在的不变量是：**每个调用 `_build_locator` 的函数都必须自己先
    调 `render_vars`**——这才是真正要守的东西。
    """
    import re

    from app.runner import ui_runner

    src = inspect.getsource(ui_runner)
    # 按顶层 def 切开，逐个函数体看“谁调了 _build_locator”
    chunks = re.split(r"\n(?=def |class )", src)
    offenders = []
    for chunk in chunks:
        if "_build_locator(" not in chunk:
            continue
        head = chunk.split("(", 1)[0].removeprefix("def ").removeprefix("class ").strip()
        if head == "_build_locator":
            continue  # 定义处
        assert "render_vars(" in chunk, f"{head} 绕过了变量渲染直接编译定位器"
        offenders.append(head)
    # 目前合法的就这两个：元素引用与步骤内联选择器
    assert sorted(offenders) == ["element_locator", "inline_locator"], offenders


def test_variable_source_is_shared_by_exec_and_debug():
    """执行引擎与调试端点必须调同一个取数函数。

    谁把其中一处改回自己 `select(Variable)`，这条红。分家的症状极其隐蔽：调试页把
    ``${token}`` 替换得好好的，正式执行却发出字面量（或反过来），两边界面都显示"成功"。
    `app/core/kv.py` 当初为解析口径立过同一个单点。
    """
    from app.api.v1.testdesign import debug_api
    from app.services.exec_engine import build_plan

    for fn in (build_plan, debug_api):
        assert "load_project_variables" in inspect.getsource(fn), f"{fn.__name__} 没走变量取数单点"


def test_debug_endpoint_renders_and_echoes_request():
    """调试端点要渲染四处（path/headers/params/body）并回声真实请求。

    回声是界面上「请求地址 / 请求参数」的唯一数据来源——前端不重算，
    所以少了这个字段就等于那两块永远是空的。
    """
    from app.api.v1.testdesign import debug_api

    src = inspect.getsource(debug_api)
    assert "render_vars(payload.path" in src, "path 没渲染"
    assert src.count("render_deep(") == 3, "headers/params/body 三处渲染不全"
    # **每个**返回分支都要带回声。这条改过两次：最早写死 3（加第二道拒发闸门时假红），
    # 后改成数 `"ok": ` 当分支数——又在加「前置回执」时假红：`pre_info` 这类
    # **内部字典**也有 "ok" 键，它们不是返回分支。现在按 AST 数真正的 `return {...}`。
    import ast
    import textwrap

    fn = ast.parse(textwrap.dedent(src)).body[0]
    returns = [
        n for n in ast.walk(fn) if isinstance(n, ast.Return) and isinstance(n.value, ast.Dict)
    ]
    assert len(returns) >= 4, f"返回分支数不对：{len(returns)}（两道拒发闸门 + 成功 + 异常）"
    for node in returns:
        keys = [k.value for k in node.value.keys if isinstance(k, ast.Constant)]
        assert "request" in keys, f"第 {node.lineno} 行那个返回分支没带请求回声"
    # 把回声写成 None 的分支只允许出现在**渲染之前**（引用用例失败、前置脚本失败都在那儿：
    # 那时 request_echo 还不存在，回声无从构造）。渲染之后再写 None 就是真丢了回声——
    # 地址拼错、变量没替上正是最常见的失败原因，界面上那两块会直接空掉。
    render_line = src[: src.index("render_vars(payload.path")].count("\n") + 1
    nulls = [
        node
        for node in returns
        if any(
            isinstance(k, ast.Constant)
            and k.value == "request"
            and isinstance(v, ast.Constant)
            and v.value is None
            for k, v in zip(node.value.keys, node.value.values)
        )
    ]
    for node in nulls:
        assert node.lineno < render_line, f"第 {node.lineno} 行在渲染之后还把请求回声写成了 None"
    assert '"request": request_echo' in src, "没有任何分支带真回声（那界面上永远是空的）"


def test_debug_request_model_accepts_project_id():
    """没有 project_id 就拿不到项目变量，``${字段名}`` 无从替换。"""
    from app.api.v1.testdesign import ApiDebugReq

    assert "project_id" in ApiDebugReq.model_fields
    assert ApiDebugReq(path="/x").project_id is None, "project_id 必须可省（外部完整 URL 场景）"


def test_builtins_endpoint_returns_the_registry_catalog():
    """清单端点直接吐 `catalog()`，不许在端点里再拼一份。"""
    from app.api.v1.testdesign import list_builtins

    assert "builtins_catalog()" in inspect.getsource(list_builtins)


async def test_builtins_endpoint_payload_shape():
    """端点返回的分组与条目要与 `catalog()` 完全一致（示例值是随机的，只比结构）。"""
    from app.api.v1.testdesign import list_builtins

    resp = await list_builtins()
    assert resp["code"] == 200

    def shape(data):
        return [(g["group"], [i["name"] for i in g["items"]]) for g in data]

    assert shape(resp["data"]) == shape(catalog())


# ==================== 8. 未命中一律拒发（§5.33） ====================
def test_find_unresolved_reports_the_offending_names():
    """报的是**占位符原文**，界面上照着它去改变量名。两种壳各自保留自己的写法。"""
    assert find_unresolved("id=${没这个变量}", {"uid": "42"}) == ["${没这个变量}"]
    assert find_unresolved("${$randomInteger}", {}) == ["${$randomInteger}"]
    assert find_unresolved("{{$randomInteger}}", {}) == ["{{$randomInteger}}"]


def test_find_unresolved_is_empty_when_everything_matches():
    """全命中必须干净：这里多报一条，用例就永远发不出去了。"""
    assert find_unresolved("/users/${uid}?t=${$timestamp}", {"uid": "42"}) == []
    assert find_unresolved("普通文本，没有占位符", {}) == []
    assert find_unresolved(None, {}) == []
    assert find_unresolved(7, {}) == []


def test_find_unresolved_accepts_source_text_not_rendered_text():
    """传的必须是渲染前的原文：变量的值里恰好带个 ``${x}`` 不算未命中。

    对着**渲染后**的文本再查一遍就会把它误判成写错——而这个值是被测系统要的原文
    （模板类接口的常见形态），拦下来就是把能跑的用例判死。
    """
    assert find_unresolved("body=${tpl}", {"tpl": "${这是值里带的}"}) == []


def test_find_unresolved_walks_containers_but_not_keys():
    """键名不渲染（`render_deep` 的既有口径），于是键上的 ``${}`` 也不参与拦截。"""
    got = find_unresolved({"a": ["${x}", {"b": "${y}"}], "${k}": "v"}, {})
    assert got == ["${x}", "${y}"], got


def test_find_unresolved_dedupes_and_keeps_order():
    assert find_unresolved(["${b}", "${a}", "${b}"], {}) == ["${b}", "${a}"]


def test_find_unresolved_ignores_empty_shells():
    """``${}`` 是笔误也是普通文本（shell 脚本、正则里都可能出现），不当占位符。"""
    assert find_unresolved("${} {{ }} $ {", {}) == []


def test_find_unresolved_hides_builtin_call_arguments():
    """报文里不许出现函数参数：第一遍已经把 ``${appSecret}`` 换成明文密钥了。

    函数名写错时残留的是 ``${$md5X(s3cr3t)}``，原样回显等于把密钥写进错误信息、
    报告和执行日志三处。
    """
    got = find_unresolved("${$md5X(${appSecret})}", {"appSecret": "s3cr3t"})
    assert got == ["${$md5X(…)}"], got
    assert "s3cr3t" not in got[0]


def test_find_unresolved_names_the_inner_variable_of_a_nested_call():
    """嵌套里真正写错的是内层变量名时，报的就是那个名字。

    由内向外逐层判就为这个：只看最外层的话，用户拿到的是"``${$md5(…)}`` 没命中"——
    函数名明明是对的，人会去翻内置函数清单，而问题在变量表里。
    """
    assert find_unresolved("${$md5(${appSecret})}", {}) == ["${appSecret}"]


def test_escape_opts_out_of_both_render_and_gate():
    """``\\${x}`` = "这段原样发出去"：渲染不替换、闸门不拦，反斜杠去掉。

    这是硬拒发唯一的出口。测模板类接口（body 里本来就带 ``${}``）全靠它，
    没有它就只剩"改被测系统"这条路。
    """
    assert render_vars("\\${uid}", {"uid": "42"}) == "${uid}", "转义的占位符被替换了"
    assert render_vars("\\{{uid}}", {"uid": "42"}) == "{{uid}}"
    assert find_unresolved("\\${没这个变量}", {}) == [], "转义了还拦，出口就是堵的"
    # 转义与真未命中同时出现：只报后者
    assert find_unresolved("\\${tpl}-${真没有}", {}) == ["${真没有}"]


def test_unresolved_error_labels_the_field_and_the_aborted_action():
    msg = unresolved_error(
        {"请求地址": "/u/${uid}", "查询参数": {"t": "${$nope}"}}, {}, aborted="未发送请求"
    )
    assert msg is not None
    assert "未发送请求" in msg
    assert "请求地址 ${uid}" in msg, msg
    assert "查询参数 ${$nope}" in msg, msg
    assert "\\${" in msg, "报文里要写明转义怎么写，否则用户没有出口"


def test_unresolved_error_is_none_when_clean():
    assert unresolved_error({"请求地址": "/u/${uid}"}, {"uid": "1"}, aborted="x") is None
    assert unresolved_error({}, {}, aborted="x") is None


def test_api_runner_refuses_to_send_and_never_touches_httpx(monkeypatch):
    """接口执行：未命中 → status=error，且**根本没发请求**。

    用一个会炸的假 httpx 钉住"没发"：只断言 error 文案的话，先发一次再判错也能过。
    """
    from app.runner import api_runner as mod

    class _Boom:
        def __init__(self, *a, **kw):
            raise AssertionError("占位符未命中却仍然发了请求")

    monkeypatch.setattr(mod.httpx, "Client", _Boom)
    runner = mod.ApiCaseRunner(base_url="http://x", variables={"uid": "42"})
    step = runner._do_request({"name": "s", "method": "GET", "url": "/u/${没这个变量}"})
    assert step.status == "error"
    assert "${没这个变量}" in (step.error or "")
    # 请求回声照样填好：报告里要能看见"本来打算发什么"
    assert step.request["url"].endswith("/u/${没这个变量}")


def test_api_runner_gate_covers_headers_params_and_body(monkeypatch):
    from app.runner import api_runner as mod

    class _Boom:
        def __init__(self, *a, **kw):
            raise AssertionError("占位符未命中却仍然发了请求")

    monkeypatch.setattr(mod.httpx, "Client", _Boom)
    runner = mod.ApiCaseRunner(base_url="http://x")
    for req, token in (
        ({"headers": {"Authorization": "Bearer ${tk}"}}, "${tk}"),
        ({"params": {"page": "${p}"}}, "${p}"),
        ({"body": {"nest": ["${b}"]}}, "${b}"),
    ):
        step = runner._do_request({"name": "s", "url": "/ok", "request": req})
        assert step.status == "error", req
        assert token in (step.error or ""), (req, step.error)


def test_api_runner_env_header_placeholder_is_also_gated(monkeypatch):
    """环境级 headers 也过闸门：``Authorization: Bearer ${token}`` 是它最典型的写法，
    而 token 没提取到时这里就是空的。"""
    from app.runner import api_runner as mod

    class _Boom:
        def __init__(self, *a, **kw):
            raise AssertionError("占位符未命中却仍然发了请求")

    monkeypatch.setattr(mod.httpx, "Client", _Boom)
    runner = mod.ApiCaseRunner(base_url="http://x", env_headers={"Authorization": "Bearer ${token}"})
    step = runner._do_request({"name": "s", "url": "/ok"})
    assert step.status == "error"
    assert "${token}" in (step.error or "")


def test_api_runner_sends_normally_when_everything_resolves(monkeypatch):
    """闸门不许误伤：全命中时照常走到 httpx（这里用假 client 断到达）。"""
    from app.runner import api_runner as mod

    sent: dict = {}

    class _Resp:
        status_code = 200
        headers: dict = {}
        # 空 cookie jar：runner 会读 resp.cookies（cookie 来源的提取器靠它），真 httpx 响应必有
        cookies: dict = {}
        text = "{}"

        def json(self):
            return {}

    class _Client:
        def __init__(self, *a, **kw):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def request(self, method, url, **kw):
            sent.update(method=method, url=url, **kw)
            return _Resp()

    monkeypatch.setattr(mod.httpx, "Client", _Client)
    runner = mod.ApiCaseRunner(base_url="http://x", variables={"uid": "42"})
    step = runner._do_request({"name": "s", "url": "/u/${uid}", "request": {"params": {"t": "${$randomInt(3,3)}"}}})
    assert step.status == "passed", step.error
    assert sent["url"] == "http://x/u/42"
    assert sent["params"] == {"t": "3"}


def test_assert_with_unresolved_expected_is_failed_not_a_literal_comparison():
    """断言里的未命中：请求已经发了拦不住，但必须说清是名字写错。

    不判错的话报文是「期望 ${uid}，实际 42」——看着像被测系统返回错了。
    """
    from app.runner.api_runner import ApiCaseRunner

    runner = ApiCaseRunner(base_url="http://x")
    case = {"assertions": [{"type": "jsonpath", "expr": "$.id", "expected": "${uid}"}]}
    got = runner._assert(case, {"status_code": 200, "body": {"id": 42}})
    assert got[0]["status"] == "failed"
    assert "${uid}" in (got[0]["error"] or "")


def test_assert_gate_does_not_swallow_other_assertions():
    """一条写错不该连累同一用例里写对的那些（与 `apply_builtins` 的邻居规则一致）。"""
    from app.runner.api_runner import ApiCaseRunner

    runner = ApiCaseRunner(base_url="http://x")
    case = {
        "assertions": [
            {"type": "jsonpath", "expr": "$.id", "expected": "${没这个变量}"},
            {"type": "status_code", "expected": 200},
        ]
    }
    got = runner._assert(case, {"status_code": 200, "body": {"id": 1}})
    assert [item["status"] for item in got] == ["failed", "passed"]


def test_step_placeholder_error_covers_value_and_locator():
    from app.runner.ui_runner import step_placeholder_error

    msg = step_placeholder_error({"value": "${没这个变量}"}, None, {})
    assert msg and "步骤值 ${没这个变量}" in msg

    msg = step_placeholder_error({}, {"locator_value": '//tr[@id="${uid}"]'}, {})
    assert msg and "定位表达式 ${uid}" in msg

    assert step_placeholder_error({"value": "${uid}"}, {"locator_value": "#a"}, {"uid": "42"}) is None
    assert step_placeholder_error({}, None, {}) is None


def test_ui_start_url_placeholder_fails_before_opening_the_browser():
    """起始页地址未命中 → 直接判失败。

    此前是拿 ``${没命中的名字}`` 去 goto，报"导航失败"，真因不在报文里。
    这条同时证明它发生在浏览器之前（没装 playwright 的机器上也必须红）。
    """
    from app.runner.ui_runner import run_ui_case

    result = run_ui_case({"id": 1, "name": "c", "url": "${没这个变量}/login"}, {}, variables={})
    assert result.status == "failed"
    assert result.steps[0].name == "打开起始页"
    assert "${没这个变量}" in (result.steps[0].error or "")


# ==================== 9. 拒发的接线 ====================
def test_api_runner_gates_before_constructing_the_client():
    """闸门必须在 `httpx.Client` 之前。

    挪到后面（比如挪进 except）就变成"先发一次再报错"——被测系统已经收到脏数据了，
    而这类改动在 diff 里看着完全无害。
    """
    from app.runner.api_runner import ApiCaseRunner

    src = inspect.getsource(ApiCaseRunner._do_request)
    assert "unresolved_error(" in src, "_do_request 没有拒发闸门"
    assert src.index("unresolved_error(") < src.index("httpx.Client"), "闸门在发请求之后"


def test_debug_endpoint_gates_before_sending():
    from app.api.v1.testdesign import debug_api

    src = inspect.getsource(debug_api)
    assert "unresolved_error(" in src, "调试端点没有拒发闸门"
    assert src.index("unresolved_error(") < src.index("httpx.AsyncClient"), "闸门在发请求之后"
    assert '"unresolved"' in src, "拒发时要把是哪些占位符单独给前端"


def test_ui_step_loop_gates_and_skips_the_screenshot():
    """未解析变量在输入前失败，且不为这个未发生的操作保存截图。"""
    from app.runner import ui_runner

    if not ui_runner.playwright_available():
        pytest.skip("未安装 playwright")
    try:
        with ui_runner._playwright_driver() as p:
            browser = p.chromium.launch(headless=True)
            browser.close()
    except Exception:
        pytest.skip("未安装 chromium 内核")

    result = ui_runner.run_ui_case({
        "id": 1, "name": "unresolved", "url": "",
        "ui_steps": [
            {"action": "goto", "value": "data:text/html,<input id='password'>"},
            {"action": "fill", "selector_type": "css", "selector": "#password", "value": "${missing}"},
        ],
    }, {}, variables={})
    assert result.steps[0].status == "passed"
    assert result.steps[1].status == "failed"
    assert "missing" in (result.steps[1].error or "")
    assert result.steps[1].artifacts == []


def test_recorded_script_rendering_stays_ungated():
    """录制脚本源码那处**刻意**不拦：JS 模板串里的 ``${x}`` 是合法源码。

    在渲染层（`render_vars`）一律拒发会把纯录制用例全部打死——所以拦截只能长在调用点上。
    这条钉住那个决定，免得下一轮"补全遗漏"时顺手加上去。
    """
    from app.runner import ui_runner, varsub

    # 只看代码、不看文档字符串与注释：那里**应该**写明这个分工，写了不算违规。
    # （用 ast 而不是把 __doc__ 减掉：文档串里的 ``\\${var}`` 在源码与 __doc__ 里不是同一串。）
    import ast
    import textwrap

    fn = ast.parse(textwrap.dedent(inspect.getsource(varsub.render_vars))).body[0]
    if isinstance(fn.body[0], ast.Expr) and isinstance(fn.body[0].value, ast.Constant):
        fn.body.pop(0)
    assert "unresolved" not in ast.unparse(fn), "渲染层自己拦了"
    line = next(
        ln for ln in inspect.getsource(ui_runner).splitlines() if "render_vars(script_source" in ln
    )
    assert "unresolved" not in line, line


# ==================== 10. 一次请求内的求值作用域（§5.34）====================
def test_same_call_twice_shares_one_value_in_a_scope():
    """一个作用域里同一个写法只求值一次。

    这是"关联字段"能测的前提：验证码接口的 captcha 与 uuid 两个字段送的是同一个 uuid，
    每处各求一次的话被测系统永远对不上，而报文上看不出是平台造成的。
    """
    scope: dict[str, str] = {}
    out = apply_builtins("a=${$uuid} b=${$uuid}", scope)
    a, b = out.split()
    assert a[2:] == b[2:], out


def test_scope_spans_fields_of_one_body():
    """用户报的原形：captcha 里的 uuid 必须等于 uuid 字段的。"""
    scope: dict[str, str] = {}
    body = render_deep(
        {"captcha": "TruckWeight@${$uuid}", "uuid": "${$uuid}"}, {}, scope
    )
    assert body["captcha"] == f"TruckWeight@{body['uuid']}"
    assert UUID4.match(body["uuid"]), body


def test_both_shells_are_one_call():
    """``${$uuid}`` 与 ``{{$uuid}}`` 是同一次调用，缓存键刻意不含外壳。

    两种壳等价是 varsub 一开始就立下的口径；缓存要是按外壳分家，
    同一个 uuid 写成两种壳就会拿到两个值——等价就成了假话。
    """
    scope: dict[str, str] = {}
    out = apply_builtins("${$uuid}|{{$uuid}}", scope)
    left, right = out.split("|")
    assert left == right, out


def test_hash_suffix_is_a_separate_instance():
    """``#后缀``是"我要多个不同值"的出口，且后缀本身不参与求值。"""
    scope: dict[str, str] = {}
    out = apply_builtins("${$uuid#a}|${$uuid#b}|${$uuid#a}", scope)
    a, b, a2 = out.split("|")
    assert a != b, "#a 与 #b 拿到了同一个值"
    assert a == a2, "同一个 #a 两处不同值"
    assert UUID4.match(a) and UUID4.match(b), out


def test_suffix_works_on_calls_with_args():
    """带参数的函数也能加后缀：``${$randomInt(1,100)#1}``（括号在前、后缀在后）。"""
    scope: dict[str, str] = {}
    out = apply_builtins("${$randomInt(5,5)#1}-${$randomInt(5,5)#2}", scope)
    assert out == "5-5", out  # 形态：后缀没被当成参数吃掉，也没让整段原样保留


def test_without_a_scope_every_occurrence_is_fresh():
    """不传 cache 的老调用点行为一个字都不变（默认参数，改动对它们零影响）。"""
    out = apply_builtins("${$uuid}|${$uuid}")
    left, right = out.split("|")
    assert left != right, "不传作用域时反而同值了"


def test_failed_call_does_not_enter_the_scope():
    """求值失败的（函数名写错/参数非法）不进缓存：它走的是"原样保留"那条路。"""
    scope: dict[str, str] = {}
    assert apply_builtins("${$randomInteger}", scope) == "${$randomInteger}"
    assert scope == {}, scope


def test_timestamp_and_its_digest_agree_in_one_scope():
    """签名场景：``ts`` 与 ``$md5(ts)`` 必须摘的是同一个毫秒。

    这条在加作用域之前是**必然失败**的（毫秒时间戳求两次几乎不可能相同），
    而失败长得像被测系统验签不过，人会去查被测系统。
    """
    import hashlib

    scope: dict[str, str] = {}
    body = render_deep(
        {"ts": "${$timestampMs}", "sign": "${$md5(${$timestampMs})}"}, {}, scope
    )
    assert body["sign"] == hashlib.md5(body["ts"].encode()).hexdigest(), body


def test_scope_does_not_leak_between_two_requests(monkeypatch):
    """两个请求之间必须重新求值——作用域泄漏是这类缓存最容易写错的方向。

    泄漏了的话，参数化数据驱动跑 N 行会拿到 N 个相同的 uuid，撞被测系统的唯一约束，
    且症状是"第 2 行起全红"，看着像数据问题。
    """
    import app.runner.api_runner as mod
    from app.runner.api_runner import ApiCaseRunner

    calls: list[dict] = []

    class FakeResp:
        status_code = 200
        headers: dict = {}
        # 空 cookie jar：runner 会读 resp.cookies（cookie 来源的提取器靠它），真 httpx 响应必有
        cookies: dict = {}

        def json(self):
            return {}

    class FakeClient:
        def __init__(self, *a, **kw):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def request(self, method, url, **kw):
            calls.append({"method": method, "url": url, **kw})
            return FakeResp()

    monkeypatch.setattr(mod.httpx, "Client", FakeClient)
    runner = ApiCaseRunner(base_url="http://x")
    case = {
        "id": 1,
        "name": "c",
        "method": "POST",
        "url": "/u",
        "request": {"body": {"a": "${$uuid}", "b": "${$uuid}"}},
    }
    runner.run(case)
    runner.run(case)

    first, second = calls[0]["json"], calls[1]["json"]
    assert first["a"] == first["b"], "同一个请求内两个字段不同值"
    assert second["a"] == second["b"], "同一个请求内两个字段不同值"
    assert first["a"] != second["a"], "第二个请求复用了上一个请求的值（作用域泄漏）"


def test_ui_case_shares_one_scope_across_steps(monkeypatch):
    """UI 侧作用域 = 整条用例：跨步骤关联（填进去、再断言那个值）是常态。

    打桩成"没装 playwright"：那条分支步骤全部 skipped 但值照样渲染，
    正好不用真开浏览器就能验作用域（本机装了 playwright，不打桩会去 goto 假地址）。
    """
    from app.runner import ui_runner
    from app.runner.ui_runner import run_ui_case

    monkeypatch.setattr(ui_runner, "playwright_available", lambda: False)
    result = run_ui_case(
        {
            "id": 1,
            "name": "c",
            "url": "http://x",
            "ui_steps": [
                {"action": "fill", "value": "${$uuid}"},
                {"action": "fill", "value": "${$uuid}"},
                {"action": "fill", "value": "${$uuid#other}"},
            ],
        },
        {},
        variables={},
    )
    values = [s.value for s in result.steps]
    assert values[0] == values[1], values
    assert values[2] != values[0], "#other 没有分家"


def test_gate_accepts_the_hash_suffix():
    """闸门不许把 ``${$uuid#a}`` 当成写错的函数名——那会变成"加了后缀就拒发"。"""
    assert find_unresolved("${$uuid#a}", {}) == []
    assert find_unresolved("${$randomInt(1,9)#x}", {}) == []
    # 写错的名字带后缀仍要报出来，且报文里保留后缀（用户靠它定位是哪一处）
    assert find_unresolved("${$uuidX#a}", {}) == ["${$uuidX#a}"]
    got = find_unresolved("${$md5X(s3cr3t)#a}", {})
    assert got == ["${$md5X(…)#a}"], got
    assert "s3cr3t" not in got[0], "脱敏被后缀绕过了"


def test_gate_probe_does_not_pin_the_scope_value():
    """闸门内部的试探渲染不许写进真实作用域。

    传了的话，一次请求里 ``${$uuid}`` 的最终值就由"检查有没有写错"那一步定下来——
    行为上碰巧也对，但作用域的所有权说不清，且检查顺序一变就换值。
    """
    scope: dict[str, str] = {}
    before = render_vars("${$uuid}", {}, scope)
    find_unresolved({"a": "${$uuid}", "b": "${没这个变量}"}, {})
    after = render_vars("${$uuid}", {}, scope)
    assert before == after
    assert len(scope) == 1, scope


def test_scope_is_reset_at_the_top_of_do_request():
    """清空必须在任何渲染之前：挪到 url 渲染之后，url 里的 ${$uuid} 就会自己一份。"""
    from app.runner.api_runner import ApiCaseRunner

    src = inspect.getsource(ApiCaseRunner._do_request)
    assert "self._eval_cache = {}" in src, "_do_request 没有重置求值作用域"
    assert src.index("self._eval_cache = {}") < src.index("self._render("), "重置晚于第一次渲染"


def test_debug_endpoint_shares_one_scope():
    """调试端点四处渲染（path/headers/params/body）必须传同一个作用域。"""
    from app.api.v1.testdesign import debug_api

    src = inspect.getsource(debug_api)
    assert "eval_cache: dict[str, str] = {}" in src, "调试端点没建求值作用域"
    assert src.count("eval_cache)") >= 4, "有渲染没接进作用域，调试与执行会分叉"


def test_builtin_nested_in_builtin_evaluates_inside_out():
    """内置函数套内置函数：先求里层，再交给外层。

    此前是把里层的**字面量**摘要（``$md5("${$timestampMs}")``），不报错、只是值恒不对。
    ``${$md5(${appSecret})}``（括号里放**用户变量**）一直好使，因为那是前一遍替换掉的——
    两种写法长得一样、行为却分家，正是最难查的那类。
    """
    import hashlib

    out = apply_builtins("${$md5(${$uuidNoDash})}")
    assert re.fullmatch(r"[0-9a-f]{32}", out or ""), out
    # 同一作用域里，里层的值与它单独出现时是同一个
    scope: dict[str, str] = {}
    both = render_deep({"raw": "${$uuidNoDash}", "sign": "${$md5(${$uuidNoDash})}"}, {}, scope)
    assert both["sign"] == hashlib.md5(both["raw"].encode()).hexdigest(), both


def test_unknown_inner_function_still_preserved():
    """里层函数名写错：整段原样保留，闸门点的是**里层**那个真名字。

    反面是照着字面量算——发出去一个由 ``${$写错的名字}`` 摘出来的哈希，形态完全正常、
    值是错的，而外层自己命中了、闸门也拦不住。
    """
    src = "${$md5(${$timestampMsX})}"
    assert apply_builtins(src) == src
    assert find_unresolved(src, {}) == ["${$timestampMsX}"]
