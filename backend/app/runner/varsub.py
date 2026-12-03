"""变量替换：``${var}`` / ``{{var}}`` 两种写法的单点实现。

api_runner 与 ui_runner 都要做这件事，口径必须完全一致——否则同一份参数化数据
在接口用例里能替换、在 UI 用例里替换不了（或反过来），排查起来极其费劲。

两遍渲染，顺序是刻意的：**先用户变量，再内置函数**（``runner/builtins.py``）。
于是 ``${$md5(${appSecret})}`` 这种嵌套能自然生效——第一遍把 ``${appSecret}`` 换成真值，
第二遍才去摘要；反过来则永远只能摘要字面量。用户变量优先也意味着项目里若真有个
叫 ``timestamp`` 的变量，``${timestamp}`` 仍取用户那份，不会被内置函数抢走。

**渲染层保留未命中的字面量，拦截交给调用点**（``find_unresolved`` / ``unresolved_error``）。
两件事分开是刻意的：
- 报文里"哪个占位符没命中"只能从保留下来的字面量得到，渲染时就抹掉的话报错只能说"有东西没替换上"；
- 这个函数还渲染**录制脚本源码**（``ui_runner`` 那处），JS 模板串里的 ``${x}`` 是合法源码，
  一律拒发会把纯录制用例全部打死。所以"该拦哪些"是调用点的判断，不是渲染层的。
"""
from __future__ import annotations

import re
from typing import Any

from app.runner.builtins import apply_builtins

# 转义：``\${x}`` / ``\{{x}}`` 表示"原样发这段文本"。渲染时先换成哨兵躲过替换，
# 最后把反斜杠去掉——被测系统收到的是干净的 ``${x}``，且不会被下面的闸门判成写错。
# 这是硬拒发唯一的出口：测模板类接口（body 里本来就带 ``${}``）全靠它。
_ESC_MARKS: tuple[tuple[str, str], ...] = (
    ("\\${", "\x00esc-d\x00"),
    ("\\{{", "\x00esc-b\x00"),
)

# 渲染后仍残留的占位符形状。内层不许再出现花括号：嵌套写法（``${$md5(${a})}``）
# 由下面的逐层扫描处理，这条正则每轮只认最内层那一个。
_LEFTOVER = re.compile(r"\{\{[^{}]*\}\}|\$\{[^{}]*\}")
# 内置函数调用的开头，供报文脱敏用
_CALL_HEAD = re.compile(r"^(?P<open>\$\{|\{\{)\s*(?P<name>\$[A-Za-z][A-Za-z0-9_]*)\s*\(")
# 多实例后缀（``${$uuid#a}``，§5.34）。脱敏时把它带回报文，用户才能定位到具体哪一处。
_CALL_TAG = re.compile(r"(#[A-Za-z0-9_]{1,32})\s*\}{1,2}$")
# 已确认解析过的占位符在探测串里的替身。刻意不含 ``${`` / ``{{``：
# **变量的值本身可能带占位符形状**（``${tpl}`` 的值是 ``${被测系统要的原文}``），
# 直接把值填回探测串，下一轮就会把那段值误判成"写错的变量名"——拿去拦人。
_SAFE = "\x00ok\x00"


def render_vars(
    text: str | None,
    variables: dict[str, Any] | None,
    cache: dict[str, str] | None = None,
) -> str | None:
    """把 text 里的 ``${var}`` / ``{{var}}`` 替换成 variables 里的值，再跑一遍内置函数。

    未命中的占位符**原样保留**（理由见模块头；拦不拦由调用点的 ``unresolved_error`` 决定）；
    ``\\${var}`` 这种转义写法只去掉反斜杠。

    :param cache: 一次请求的**内置函数求值作用域**（§5.34）。同一个 dict 传给一次请求的
        全部渲染调用，``${$uuid}`` 在多个字段里就是同一个值。细节见
        ``builtins.apply_builtins``；不传则每处各求一次，与加它之前一致。

    注意这里只在 ``not text`` 时短路。曾经的写法是 ``not text or not variables``，
    那会让没配任何变量的项目整条跳过渲染——内置函数于是退化成"必须先建个变量才生效"。
    """
    if not text:
        return text
    escaped = "\\$" in text or "\\{" in text
    if escaped:
        for raw, mark in _ESC_MARKS:
            text = text.replace(raw, mark)
    if variables:
        for key, value in variables.items():
            text = text.replace("${%s}" % key, str(value)).replace("{{%s}}" % key, str(value))
    text = apply_builtins(text, cache)
    if escaped and text:
        for raw, mark in _ESC_MARKS:
            text = text.replace(mark, raw[1:])
    return text


def render_deep(
    value: Any,
    variables: dict[str, Any] | None,
    cache: dict[str, str] | None = None,
) -> Any:
    """递归渲染容器（dict / list）里的字符串，非字符串标量原样返回。

    键名刻意不渲染：``${}`` 出现在 JSON 的 key 上属于笔误，渲染它只会把结构改坏。

    单独放在这里而不是 ``api_runner`` 的私有方法里，是因为接口调试端点
    （``api/v1/testdesign.debug_api``）要对 body / params 做同一件事。之前那份
    实现是 ``ApiRunner._render_deep``，调试端点抄一遍的话，"JSON body 里的
    ``${uid}`` 到底替不替换"就会在调试与执行之间分叉。

    ``cache`` 一路透传：一次请求的 body 与 headers 里的 ``${$uuid}`` 因此同值（§5.34）。
    """
    if isinstance(value, str):
        return render_vars(value, variables, cache)
    if isinstance(value, dict):
        return {k: render_deep(v, variables, cache) for k, v in value.items()}
    if isinstance(value, list):
        return [render_deep(v, variables, cache) for v in value]
    return value


def _display(token: str) -> str:
    """报文里显示的占位符写法。

    内置函数调用只留函数名：括号里的参数**可能是明文密钥**
    （``${$md5X(s3cr3t)}`` —— 函数名写错时整段都会进报文），
    原样回显等于把密钥写进错误信息、报告和执行日志三处。

    ``#后缀``（§5.34 的多实例写法）保留：用户要靠它在自己那段文本里找到出错的那一处。
    """
    token = token.replace(_SAFE, "…")
    head = _CALL_HEAD.match(token)
    if not head:
        return token
    close = "}}" if token.startswith("{{") else "}"
    tag = _CALL_TAG.search(token)
    return head.group("open") + head.group("name") + "(…)" + (tag.group(1) if tag else "") + close


def _scan_text(text: str, variables: dict[str, Any] | None, out: list[str]) -> None:
    """由内向外逐层检查一段文本里的占位符，把不会命中的收进 out。

    每轮只取**最内层**的占位符（``_LEFTOVER`` 不许内层再有花括号），单独渲染一遍：
    渲染后还等于自身就是没命中。判完一律换成 ``_SAFE`` 替身再进下一轮——
    换成真实值的话，"变量的值里恰好带 ``${x}``"会在下一轮被当成写错的名字拦下来
    （那才是被测系统要的原文，模板类接口的常见形态）。

    嵌套 ``${$md5(${appSecret})}`` 于是报的是 ``${appSecret}`` 这个真名字，
    而不是外面那层函数调用。

    这里的试探渲染**刻意不传 cache**：闸门只关心"会不会命中"，值本身用不上，
    传进去等于让探测决定一次请求里 ``${$uuid}`` 的最终值（§5.34）。
    """
    work = text
    for _ in range(8):  # 层数上限：真实写法最多两三层，够了还剩着就不是人写的
        tokens = _LEFTOVER.findall(work)
        if not tokens:
            return
        for token in tokens:
            inner = token[2:-2] if token.startswith("{{") else token[2:-1]
            if inner.strip() and render_vars(token, variables) == token:
                shown = _display(token)
                if shown not in out:
                    out.append(shown)
            work = work.replace(token, _SAFE)


def _collect_unresolved(value: Any, variables: dict[str, Any] | None, out: list[str]) -> None:
    if isinstance(value, dict):
        for item in value.values():  # 键名不渲染，也就不参与检查（与 render_deep 同口径）
            _collect_unresolved(item, variables, out)
        return
    if isinstance(value, (list, tuple)):
        for item in value:
            _collect_unresolved(item, variables, out)
        return
    if not isinstance(value, str) or not value or ("$" not in value and "{" not in value):
        return
    probe = value
    for raw, _mark in _ESC_MARKS:
        probe = probe.replace(raw, "")  # 转义的整段摘掉：用户明说了要原样发
    _scan_text(probe, variables, out)


def find_unresolved(value: Any, variables: dict[str, Any] | None) -> list[str]:
    """列出 value（可含 dict / list 容器）里**不会命中**的占位符，去重保序。

    传进来的必须是**渲染前的原文**：内部会逐个占位符自己渲染一遍。
    """
    out: list[str] = []
    _collect_unresolved(value, variables, out)
    return out


def unresolved_error(
    fields: dict[str, Any], variables: dict[str, Any] | None, *, aborted: str
) -> str | None:
    """把未命中的占位符汇总成一句可直接落到 error 上的报文；全部命中返回 ``None``。

    :param fields: ``{"请求地址": url, "请求头": headers, …}``，值可以是容器；标签直接上界面。
    :param aborted: 因此没做的那件事，如"未发送请求"。

    报文口径集中在这里：三个执行层（接口执行 / UI 执行 / 接口调试）措辞必须一致，
    各自拼一句的话，同一个错误在三个页面上会长出三种说法。
    """
    parts: list[str] = []
    for label, value in fields.items():
        found = find_unresolved(value, variables)
        if found:
            parts.append(f"{label} {'、'.join(found)}")
    if not parts:
        return None
    return (
        f"占位符未命中，{aborted}：" + "；".join(parts) + "。"
        "请核对变量名与内置函数名（清单见参数编辑器上的「变量/函数」）；"
        "确实要把这段文本原样发出去，写成 \\${…} 或 \\{{…}} 转义。"
    )


# scheme 的 RFC 形状，**锚在开头**：`/redirect?to=http://x` 这种路径里带 :// 的不算有 scheme。
_SCHEME = re.compile(r"^[a-zA-Z][a-zA-Z0-9+.\-]*://")


def is_absolute_url(s: str | None) -> bool:
    """地址是否已能独立定位资源（即不该再拼 base_url）。

    判据复用上面的 ``_SCHEME``（要求 ``scheme://``），而不是 ``urlsplit().scheme``
    或 ``startswith("http")``——三者实测差别很大：

    * ``startswith("http")``：``httpbin/foo`` 这种相对路径会被判成绝对地址，
      于是跳过 base_url 拼接、最后导航/请求到一个不存在的地方。
    * ``urlsplit("localhost:3088/api").scheme`` == ``"localhost"``、
      ``urlsplit("C:/x").scheme`` == ``"c"``——host:port 和 Windows 盘符都会被
      当成 scheme。要求 ``//`` 才能把它们与真 scheme 分开。
    * ``_SCHEME`` 放过 ``file://``：UI 用例拿本地 HTML 当起始页是真实用法，
      限定 http/https 白名单会把它拼坏。
    """
    return bool(_SCHEME.match(s or ""))


def join_base_url(base_url: str | None, path: str | None) -> str:
    """按环境 base_url 拼出完整地址；path 自带 scheme 时原样返回。

    **刻意不用 ``urllib.parse.urljoin``**：它会丢掉 base_url 的子路径——
    ``urljoin("https://a.com/api/v1", "/users")`` 得到 ``https://a.com/users``，
    而环境 base_url 配成 ``https://host/api/v1`` 是常见写法，换过去等于把这类
    现有用例全部打死。这里要的是"前缀拼接"语义，不是 RFC 的相对引用解析。
    """
    p = (path or "").strip()
    if is_absolute_url(p):
        return p
    base = (base_url or "").strip()
    if not base:
        # 没选环境：原样返回，让 unroutable_url_error 去报"该去哪儿补"
        return p
    if not p:
        return base.rstrip("/")
    # 两边各去一次斜杠再补一个：旧写法是裸 ``base + path``，path 不带前导斜杠时
    # 会拼出 ``https://a.com/api/v1users`` 这种粘连地址。
    return base.rstrip("/") + "/" + p.lstrip("/")



def unroutable_url_error(
    url: str, *, base_url: str, path: str, aborted: str, path_label: str = "接口路径"
) -> str | None:
    """拼不出完整 URL 时给一句能定位的报文；拼得出返回 ``None``。

    :param url: 已拼好的地址（``base_url + path``），判据只看它有没有 scheme。
    :param base_url: 环境的 base_url，空串表示本次执行没选环境。
    :param path: 接口/用例上写的那个地址原文，用来在报文里点名。
    :param aborted: 因此没做的那件事，如"未发送请求"/"未打开页面"。

    **为什么要有这个闸门**：``base_url`` 只有选了环境才有值（``exec_engine.build_plan``
    里是 ``base_url = ""``，仅 ``if env_id:`` 时才填），而接口资产存的是相对路径。
    两者一撞，httpx 抛的是
    ``Request URL is missing an 'http://' or 'https://' protocol.``——那句话既不说是哪个
    接口、也不说该去哪儿补，而它会一路透到夹具提示和报告首屏上（2026-08-22 用户报障：
    执行 #1 的报告首屏只有这一句英文）。

    两种成因分开报，因为**修法完全不同**：没选环境要去「新建执行」里选，
    base_url 漏了协议头要去「项目配置 · 环境管理」里改。同一句英文对应两件事，
    是这个报障最难查的地方。

    只在**完全没有 scheme** 时开火：``file://`` 之类交给驱动自己报，别让这个闸门
    替它判"不支持"。
    """
    if _SCHEME.match(url or ""):
        return None
    if not base_url:
        return (
            f"拼不出完整 URL，{aborted}：{path_label}「{path}」是相对路径，"
            "而本次执行没有选择环境（base_url 为空）。"
            "请在「新建执行」里选择一个环境，或把这个地址写成含 http:// 的完整地址。"
        )
    return (
        f"拼不出完整 URL，{aborted}：环境的 base_url「{base_url}」缺少协议头，"
        f"拼出来的「{url}」不是合法地址。"
        f"请到「项目配置 · 环境管理」把它改成 http://{base_url} 这样的完整写法。"
    )
