"""内置函数（Apifox 式动态值）：``${$uuid}`` / ``{{$randomInt(1,100)}}``。

**为什么带 `$` 前缀**：内置函数与用户变量是两个命名空间。项目里恰好有个叫
``timestamp`` 的全局变量时，``${timestamp}`` 仍然取用户那份（``varsub`` 里用户变量
先渲染），要内置的那份得写 ``${$timestamp}``。少了这个前缀，加一个内置函数就可能
悄悄改掉某个已有项目的变量含义。

**未命中在这一层原样保留**：函数名写错（``${$randomInteger}``）、参数不合法
（``${$randomInt(a,b)}``）、缺必填参数（``${$md5}``）都保持字面量不动。理由与
``varsub.render_vars`` 那条相同——静默换成空串会把"名字写错"伪装成"值传空了"。
**拦不拦是调用点的事**：接口调试与接口执行都在发请求前拒发、并从这段保留下来的
字面量里报出"是哪个名字写错了"（``varsub.unresolved_error``，见 §5.33）。

**加函数只改这一处**：清单端点 ``GET /design/builtins`` 与前端面板都由 ``catalog()``
生成，所以不存在"函数加了、清单没加"或"清单写了、其实没实现"这两种漂移。

**同一次请求内同一个写法只求值一次**（``apply_builtins`` 的 ``cache``，§5.34）：
``${$uuid}`` 在 captcha 与 uuid 两个字段里得是同一个值，否则这类关联字段的接口没法测。
要在一次请求里拿多个不同值就加后缀区分：``${$uuid#a}`` / ``${$uuid#b}``。

时间类函数取**本机时间**（不是 UTC）：这些值是造给被测系统的测试数据，写用例的人
说"现在"指的就是自己表上的时间。库里的时间戳走的是另一套（``models/mixins.utcnow``），
两者不相干。
"""
from __future__ import annotations

import base64
import hashlib
import random
import re
import string
import time
import urllib.parse
import uuid
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any

_DEFAULT_DATETIME_FMT = "%Y-%m-%d %H:%M:%S"
_DEFAULT_DATE_FMT = "%Y-%m-%d"
# 随机串/随机小数的上限：``${$randomString(99999999)}`` 一个手滑不该把内存吃光
_MAX_STRING_LEN = 1024
_MAX_FLOAT_DIGITS = 10


# ---- 参数解析 --------------------------------------------------------------
def _unquote(text: str) -> str:
    """去掉成对的外层引号。用户想保留首尾空格时可以写 ``$md5(" a ")``。"""
    if len(text) >= 2 and text[0] == text[-1] and text[0] in "\"'":
        return text[1:-1]
    return text


def _split_args(raw: str) -> list[str]:
    """按逗号切参数，每段去空白与外层引号。空参数列表返回 []。"""
    if not raw.strip():
        return []
    return [_unquote(part.strip()) for part in raw.split(",")]


def _int_arg(args: list[str], idx: int, default: int) -> int:
    return int(args[idx]) if len(args) > idx and args[idx] != "" else default


# ---- 时间 ------------------------------------------------------------------
def _fn_timestamp(_args: list[str]) -> str:
    return str(int(time.time()))


def _fn_timestamp_ms(_args: list[str]) -> str:
    return str(int(time.time() * 1000))


def _fn_datetime(args: list[str]) -> str:
    return datetime.now().strftime(args[0] if args else _DEFAULT_DATETIME_FMT)


def _fn_date(args: list[str]) -> str:
    """``$date`` 今天；``$date(-1)`` 昨天；``$date(1, %Y/%m/%d)`` 明天且自定义格式。"""
    offset = _int_arg(args, 0, 0)
    fmt = args[1] if len(args) > 1 and args[1] else _DEFAULT_DATE_FMT
    return (datetime.now() + timedelta(days=offset)).strftime(fmt)


def _fn_time(_args: list[str]) -> str:
    return datetime.now().strftime("%H:%M:%S")


# ---- 标识 ------------------------------------------------------------------
def _fn_uuid(_args: list[str]) -> str:
    return str(uuid.uuid4())


def _fn_uuid_nodash(_args: list[str]) -> str:
    return uuid.uuid4().hex


# ---- 随机 ------------------------------------------------------------------
def _fn_random_int(args: list[str]) -> str:
    """无参 0–9999；一个参数是上界（0–N）；两个参数是闭区间。上下界写反了自动换回来。"""
    if not args:
        low, high = 0, 9999
    elif len(args) == 1:
        low, high = 0, int(args[0])
    else:
        low, high = int(args[0]), int(args[1])
    if low > high:
        low, high = high, low
    return str(random.randint(low, high))


def _fn_random_float(args: list[str]) -> str:
    if not args:
        low, high = 0.0, 1.0
    elif len(args) == 1:
        low, high = 0.0, float(args[0])
    else:
        low, high = float(args[0]), float(args[1])
    if low > high:
        low, high = high, low
    digits = max(0, min(_int_arg(args, 2, 2), _MAX_FLOAT_DIGITS))
    return f"{random.uniform(low, high):.{digits}f}"


def _fn_random_string(args: list[str]) -> str:
    length = max(1, min(_int_arg(args, 0, 8), _MAX_STRING_LEN))
    alphabet = string.ascii_lowercase + string.digits
    return "".join(random.choice(alphabet) for _ in range(length))


def _fn_random_bool(_args: list[str]) -> str:
    return random.choice(("true", "false"))


def _fn_random_pick(args: list[str]) -> str:
    if not args:
        raise ValueError("$randomPick 至少要给一个候选值")
    return random.choice(args)


# 中文姓名/手机号/邮箱是国内测试数据里最常填的三样，为它们引一整个 faker 不值得
_SURNAMES = "赵钱孙李周吴郑王冯陈褚卫蒋沈韩杨朱秦许何吕张孔曹严华金魏陶姜谢邹"
_GIVEN_CHARS = "伟芳娜秀敏静丽强磊洋勇艳杰娟涛明超霞平刚桂英文军新建国志华云曦"


def _fn_random_name(_args: list[str]) -> str:
    given = "".join(random.choice(_GIVEN_CHARS) for _ in range(random.choice((1, 2))))
    return random.choice(_SURNAMES) + given


def _fn_random_phone(_args: list[str]) -> str:
    tail = "".join(random.choice(string.digits) for _ in range(9))
    return "1" + random.choice("3456789") + tail


def _fn_random_email(args: list[str]) -> str:
    domain = args[0] if args and args[0] else "example.com"
    return f"{_fn_random_string(['8'])}@{domain}"


# ---- 编码 ------------------------------------------------------------------
# 这三个收「整段原文」而不是切好的参数（raw_arg=True）：签名串里带逗号和空格是常态，
# 切完再拼回去必然丢掉逗号两侧的空白。
def _fn_md5(args: list[str]) -> str:
    return hashlib.md5(args[0].encode("utf-8")).hexdigest()


def _fn_base64(args: list[str]) -> str:
    return base64.b64encode(args[0].encode("utf-8")).decode("ascii")


def _fn_urlencode(args: list[str]) -> str:
    return urllib.parse.quote(args[0], safe="")


# ---- 注册表 ----------------------------------------------------------------
@dataclass(frozen=True)
class Builtin:
    """一个内置函数。``signature``/``description`` 直接上界面，写给用户看。

    ``example_args`` 同时决定两件事：清单里那条「可直接复制的调用写法」（``usage``）
    与「示例输出」（``catalog()`` 现场求值）。一处定义，界面上两栏不会互相矛盾。
    ``raw_arg=True`` 表示函数收括号里的整段原文，且**必须带括号**。
    """

    name: str
    group: str
    signature: str
    description: str
    fn: Callable[[list[str]], Any]
    example_args: tuple[str, ...] = field(default_factory=tuple)
    raw_arg: bool = False

    @property
    def usage(self) -> str:
        """``${$randomInt(1,100)}`` 这种可以直接粘进参数框的完整写法。"""
        call = f"({','.join(self.example_args)})" if self.example_args else ""
        return "${$%s%s}" % (self.name, call)


def _reg(*specs: Builtin) -> dict[str, Builtin]:
    return {spec.name: spec for spec in specs}


GROUP_TIME = "时间"
GROUP_ID = "标识"
GROUP_RANDOM = "随机"
GROUP_ENCODE = "编码"

REGISTRY: dict[str, Builtin] = _reg(
    Builtin("timestamp", GROUP_TIME, "$timestamp", "当前秒级时间戳（10 位）", _fn_timestamp),
    Builtin("timestampMs", GROUP_TIME, "$timestampMs", "当前毫秒级时间戳（13 位）", _fn_timestamp_ms),
    Builtin(
        "datetime", GROUP_TIME, "$datetime(格式?)",
        "当前日期时间，默认 2026-08-20 15:04:05；可传 strftime 格式，如 ${$datetime(%Y/%m/%d %H:%M)}",
        _fn_datetime,
    ),
    Builtin(
        "date", GROUP_TIME, "$date(偏移天数?, 格式?)",
        "日期，默认今天；${$date(-1)} 昨天、${$date(7)} 七天后、${$date(0, %Y%m%d)} 紧凑格式",
        _fn_date,
    ),
    Builtin("time", GROUP_TIME, "$time", "当前时间 15:04:05", _fn_time),
    Builtin("uuid", GROUP_ID, "$uuid", "带连字符的 UUID v4", _fn_uuid),
    Builtin("uuidNoDash", GROUP_ID, "$uuidNoDash", "去掉连字符的 32 位 UUID", _fn_uuid_nodash),
    Builtin(
        "randomInt", GROUP_RANDOM, "$randomInt(最小值?, 最大值?)",
        "随机整数（闭区间）。无参 0–9999，一个参数视为上界",
        _fn_random_int, example_args=("1", "100"),
    ),
    Builtin(
        "randomFloat", GROUP_RANDOM, "$randomFloat(最小值?, 最大值?, 小数位?)",
        "随机小数，默认 0–1 保留 2 位小数",
        _fn_random_float, example_args=("0", "10", "2"),
    ),
    Builtin(
        "randomString", GROUP_RANDOM, "$randomString(长度?)",
        f"随机小写字母与数字串，默认 8 位，最长 {_MAX_STRING_LEN}",
        _fn_random_string, example_args=("8",),
    ),
    Builtin("randomBool", GROUP_RANDOM, "$randomBool", "随机 true / false", _fn_random_bool),
    Builtin(
        "randomPick", GROUP_RANDOM, "$randomPick(值1, 值2, …)",
        "从给定候选里随机取一个",
        _fn_random_pick, example_args=("北京", "上海", "广州"),
    ),
    Builtin("randomName", GROUP_RANDOM, "$randomName", "随机中文姓名", _fn_random_name),
    Builtin("randomPhone", GROUP_RANDOM, "$randomPhone", "随机 11 位手机号", _fn_random_phone),
    Builtin(
        "randomEmail", GROUP_RANDOM, "$randomEmail(域名?)",
        "随机邮箱，默认域名 example.com",
        _fn_random_email, example_args=("example.com",),
    ),
    Builtin(
        "md5", GROUP_ENCODE, "$md5(文本)",
        "MD5 十六进制摘要。括号里可嵌变量：${$md5(${appSecret})} 会先替换变量再摘要",
        _fn_md5, example_args=("hello",), raw_arg=True,
    ),
    Builtin(
        "base64", GROUP_ENCODE, "$base64(文本)", "Base64 编码（UTF-8）",
        _fn_base64, example_args=("hello",), raw_arg=True,
    ),
    Builtin(
        "urlencode", GROUP_ENCODE, "$urlencode(文本)", "URL 编码，斜杠等保留字符一并转义",
        _fn_urlencode, example_args=("a b/c",), raw_arg=True,
    ),
)

# 分组展示顺序（界面按这个顺序排；REGISTRY 的声明顺序决定组内顺序）
GROUP_ORDER: tuple[str, ...] = (GROUP_TIME, GROUP_ID, GROUP_RANDOM, GROUP_ENCODE)


# ---- 渲染 ------------------------------------------------------------------
# 函数名后面的括号内不允许再出现括号：嵌套调用没实现，写了也只会原样保留。
# 末尾可跟 ``#后缀``（``${$uuid#a}``）：只用来区分同一次请求里的多个实例，见 apply_builtins。
_CALL = (
    r"\$(?P<name>[A-Za-z][A-Za-z0-9_]*)\s*(?:\(\s*(?P<args>[^()]*?)\s*\))?"
    r"(?:#(?P<tag>[A-Za-z0-9_]{1,32}))?"
)
_FORMS: tuple[re.Pattern[str], ...] = (
    re.compile(r"\{\{\s*" + _CALL + r"\s*\}\}"),
    re.compile(r"\$\{\s*" + _CALL + r"\s*\}"),
)
# 参数里剩下的占位符（里层没求出来）。参数不许含括号，所以只可能是这两种形状。
_UNRESOLVED_ARG = re.compile(r"\$\{[^{}]*\}|\{\{[^{}]*\}\}")


def _cache_key(match: re.Match[str]) -> str:
    """求值缓存的键：函数名 + 参数原文 + ``#后缀``。

    **刻意不含外壳**：``${$uuid}`` 与 ``{{$uuid}}`` 是同一次调用，同一次请求内该同值
    （两种壳等价是 ``varsub`` 一开始就立下的口径，缓存跟着它走）。
    """
    return f"{match.group('name')}({match.group('args') or ''})#{match.group('tag') or ''}"


def _replace(match: re.Match[str], cache: dict[str, str] | None) -> str:
    spec = REGISTRY.get(match.group("name"))
    if spec is None:
        return match.group(0)  # 不认识的函数名：原样保留
    raw = match.group("args")
    key = _cache_key(match)
    if cache is not None and key in cache:
        return cache[key]
    try:
        if spec.raw_arg:
            if raw is None:
                return match.group(0)  # ${$md5} 少了括号：原样保留，别去摘要空串
            args = [_unquote(_inner(raw, cache))]
        else:
            args = _split_args(_inner(raw or "", cache))
        out = str(spec.fn(args))
    except Exception:  # noqa: BLE001 —— 参数不合法/函数内部抛错，一律原样保留
        return match.group(0)
    if cache is not None:
        cache[key] = out  # 失败的不进缓存：下次仍走原样保留那条路
    return out


def _inner(raw: str, cache: dict[str, str] | None) -> str:
    """先把括号里的内置函数求出来，再交给外层函数。

    ``${$md5(${$timestampMs})}`` 这种签名写法此前摘的是**字面量** ``${$timestampMs}``：
    ``varsub`` 的两遍是"先用户变量、再内置函数"，所以括号里放**用户变量**一直好使
    （``${$md5(${appSecret})}``），放**内置函数**却从来没生效——而且不报错，
    只是签名恒对不上，看着像被测系统验签有问题。

    递归安全：参数里不许再有括号（``_CALL`` 的 ``[^()]*?``），所以传进来的一定比原串短。
    共用同一个 ``cache``，于是 ``${$timestampMs}`` 单独送一个字段、又被 md5 摘一遍时，
    两处是同一个毫秒。

    里层没求出来就抛，让外层走"原样保留"那条既有路径（见 ``_replace`` 的 except）。
    照着字面量算的话会发出一个"由 ``${$写错的名字}`` 摘出来的哈希"——形态完全正常、
    值是错的，而闸门管不着外层（外层自己命中了），真因就此消失。
    """
    if "$" not in raw and "{" not in raw:
        return raw
    out = apply_builtins(raw, cache) or raw
    if _UNRESOLVED_ARG.search(out):
        raise ValueError(f"内层占位符未解析: {out}")
    return out


def apply_builtins(text: str | None, cache: dict[str, str] | None = None) -> str | None:
    """把 ``${$fn}`` / ``{{$fn}}`` 换成函数返回值。没有 ``$`` 的文本直接原样返回。

    :param cache: **一次请求的求值作用域**（§5.34）。传了同一个 dict 的多次调用里，
        同一个写法只求值一次——``{"captcha": "x@${$uuid}", "uuid": "${$uuid}"}``
        两处于是拿到同一个 uuid，这类"字段之间要对得上"的接口（验证码关联、
        ``ts`` + ``$md5(ts)`` 签名）才测得了。签名那种更隐蔽：毫秒时间戳求两次必然不同，
        签名恒失败，且报文上看不出是平台造的。

        不传（``None``）则每出现一次求一次值，与加缓存之前完全一致。

        想在同一次请求里拿到**多个不同**的值就加后缀：``${$uuid#a}`` 与 ``${$uuid#b}``
        是两个键。后缀参与键、不参与求值，所以不需要为它开特例。
    """
    if not text or "$" not in text:
        return text
    for pattern in _FORMS:
        text = pattern.sub(lambda m: _replace(m, cache), text)
    return text


def apply_builtins_deep(value: Any, cache: dict[str, str] | None = None) -> Any:
    """对 dict / list / str 结构里的**每个字符串**套用 ``apply_builtins``，共享同一个 cache。

    压测与其它"要对整段请求体求值"的地方用：接口的 headers / params / JSON body（都是
    dict）里都可能埋 ``${$uuid}``，而 captcha 与 uuid 两个字段要拿到同一个 uuid——靠的
    就是全程传同一个 ``cache``（§5.34）。只动值不动 dict 的键：内置函数写在键名上没有
    意义，渲染键还会改坏结构。非字符串（数字 / 布尔 / None）原样返回。
    """
    if isinstance(value, str):
        return apply_builtins(value, cache)
    if isinstance(value, dict):
        return {k: apply_builtins_deep(v, cache) for k, v in value.items()}
    if isinstance(value, list):
        return [apply_builtins_deep(v, cache) for v in value]
    return value


def catalog() -> list[dict[str, Any]]:
    """给界面用的清单（``GET /design/builtins``）。示例输出**现场求值**，是真产物。"""
    grouped: dict[str, list[dict[str, Any]]] = {}
    for spec in REGISTRY.values():
        try:
            example = str(spec.fn(list(spec.example_args)))
        except Exception:  # noqa: BLE001 —— 示例炸了不该让整张清单打不开
            example = ""
        grouped.setdefault(spec.group, []).append(
            {
                "name": spec.name,
                "group": spec.group,
                "signature": spec.signature,
                "usage": spec.usage,
                "description": spec.description,
                "example": example,
            }
        )
    ordered = [g for g in GROUP_ORDER if g in grouped]
    ordered += [g for g in grouped if g not in GROUP_ORDER]
    return [{"group": g, "items": grouped[g]} for g in ordered]
