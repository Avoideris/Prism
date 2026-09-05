"""``base_url`` 与地址原文怎么拼 —— 三个执行层共用同一个口径。

**为什么单独一份**：这条口径此前有两套实现。UI 那条路（``ui_runner``）判过绝对地址，
API 那条路（``api_runner``）是裸 ``base_url + path`` 无条件拼接，于是同一个界面上
两种用例类型行为不一致：用例详情页的「起始地址」输入框 placeholder 明说了可以填
``https://example.com/login``，UI 用例这么填是对的，API 用例这么填 + 选了环境
会拼出 ``https://envhttps://example.com/login``。

本文件同时钉住两个**刻意不用标准库**的决定，它们都是实测出来的：

1. 不用 ``urllib.parse.urljoin``——它按 RFC 解析相对引用，会丢掉 base_url 的子路径。
2. 判据不用 ``urlsplit().scheme``——它把 ``localhost:3088`` 的 scheme 判成 ``localhost``。
"""
from __future__ import annotations

import pytest

from app.runner.api_runner import ApiCaseRunner
from app.runner.varsub import is_absolute_url, join_base_url


# ==================== 1. 判据 ====================
@pytest.mark.parametrize(
    "text",
    [
        "http://a.com/x",
        "https://a.com",
        "HTTPS://A.com/x",  # 大写 scheme 也算，别让人踩大小写
        "file:///C:/local.html",  # UI 用例拿本地 HTML 当起始页是真实用法
        "ws://a.com/socket",
    ],
)
def test_absolute_urls_are_recognised(text):
    assert is_absolute_url(text) is True


@pytest.mark.parametrize(
    "text",
    [
        "/login",
        "login",
        "",
        None,
        "api/v1/users",
    ],
)
def test_relative_paths_are_recognised(text):
    assert is_absolute_url(text) is False


def test_httpbin_style_path_is_not_mistaken_for_an_absolute_url():
    """``startswith("http")`` 会把它判成完整地址——这是换掉那个写法的直接原因。

    UI 用例填 ``httpbin/foo`` 这种相对路径时，旧判据让它跳过 base_url 拼接，
    然后浏览器拿一个不完整地址去 goto，报的是「导航失败」，真因不在报文里。
    """
    assert "httpbin/foo".startswith("http") is True, "前提：旧判据确实会误判"
    assert is_absolute_url("httpbin/foo") is False


def test_host_port_and_drive_letter_are_not_schemes():
    """判据要求 ``//``，所以 host:port 与 Windows 盘符不会被当成 scheme。

    ``urlsplit("localhost:3088/api").scheme`` 是 ``"localhost"``、
    ``urlsplit("C:/x").scheme`` 是 ``"c"``——换成 urlsplit 判据这两个都会被
    误判成绝对地址，然后跳过拼接发到一个不存在的地方。
    """
    from urllib.parse import urlsplit

    assert urlsplit("localhost:3088/api").scheme == "localhost", "前提：urlsplit 确实这么判"
    assert urlsplit("C:/x").scheme == "c"

    assert is_absolute_url("localhost:3088/api") is False
    assert is_absolute_url("C:/x") is False


def test_scheme_must_be_anchored_at_the_start():
    """``/redirect?to=http://x`` 是相对路径，不能因为串里有 ``://`` 就放过。"""
    assert is_absolute_url("/redirect?to=http://evil.com") is False


# ==================== 2. 拼接 ====================
@pytest.mark.parametrize(
    "base,path,expected",
    [
        # 常规
        ("https://a.com", "/login", "https://a.com/login"),
        ("https://a.com/", "/login", "https://a.com/login"),
        # path 不带前导斜杠：旧写法 base + path 会粘连成 ".../v1users"
        ("https://a.com/api/v1", "users", "https://a.com/api/v1/users"),
        ("https://a.com/api/v1/", "users", "https://a.com/api/v1/users"),
        # 绝对地址原样返回，一个字符都不加
        ("https://env.example.com", "https://real.com/x", "https://real.com/x"),
        ("https://env.example.com", "file:///C:/x.html", "file:///C:/x.html"),
        # 没选环境：原样返回，交给 unroutable_url_error 去报该去哪儿补
        ("", "/login", "/login"),
        (None, "/login", "/login"),
        # 空路径不该拼出一个尾斜杠地址
        ("https://a.com/", "", "https://a.com"),
        # 前后空白是人手填出来的，不该带进请求
        ("  https://a.com  ", "  /login  ", "https://a.com/login"),
    ],
)
def test_join(base, path, expected):
    assert join_base_url(base, path) == expected


def test_base_url_subpath_is_preserved_because_urljoin_would_drop_it():
    """环境 base_url 配成 ``https://host/api/v1`` 是常见写法，子路径必须保住。

    ``urljoin`` 在这里是错的工具：它按 RFC 把 ``/users`` 当**根相对**引用解析，
    结果是 ``https://a.com/users``——``/api/v1`` 整段没了。换过去等于把所有
    base_url 带子路径的现有用例打死，所以这条断言是那个决定的看门人。
    """
    from urllib.parse import urljoin

    assert urljoin("https://a.com/api/v1", "/users") == "https://a.com/users", (
        "前提：urljoin 确实会丢子路径"
    )
    assert join_base_url("https://a.com/api/v1", "/users") == "https://a.com/api/v1/users"


def test_protocol_relative_path_is_treated_as_relative():
    """``//evil.com/x`` 没有 scheme，按相对路径拼。

    urljoin 会把它解析成换主机（``https://evil.com/x``）——那是把"拼前缀"
    悄悄变成"可以被数据改写目标主机"，不是这里要的语义。
    """
    # lstrip("/") 把两个前导斜杠都吃掉，于是它彻底降级成一个普通路径段，
    # 连"协议相对"的形状都不剩——数据改不了目标主机，这正是想要的结果。
    assert join_base_url("https://a.com/api", "//evil.com/x") == "https://a.com/api/evil.com/x"


# ==================== 3. API 执行层真的用上了 ====================
class _FakeResp:
    status_code = 200
    headers: dict = {}
    cookies: dict = {}
    text = "{}"

    def json(self):
        return {"ok": True}


def _record_sent(monkeypatch) -> list[str]:
    """把 httpx 换成只记地址的假 client。"""
    from app.runner import api_runner as mod

    sent: list[str] = []

    class FakeClient:
        def __init__(self, *a, **kw):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def request(self, method, url, **kw):
            sent.append(url)
            return _FakeResp()

    monkeypatch.setattr(mod.httpx, "Client", FakeClient)
    return sent


def test_absolute_step_url_ignores_the_environment(monkeypatch):
    """选了环境 + 步骤地址写成完整链接 → 按完整链接发，不拼 base_url。

    这是修好的那个 bug：旧写法发出去的是
    ``https://env.example.comhttps://real.example.com/ping``。
    """
    sent = _record_sent(monkeypatch)
    runner = ApiCaseRunner(base_url="https://env.example.com")
    step = runner._do_request(
        {"name": "s", "method": "GET", "url": "https://real.example.com/ping"}
    )

    assert step.status == "passed", step.error
    assert sent == ["https://real.example.com/ping"]
    # 请求回声也要是这个地址：界面上「请求地址」栏显示的就是它
    assert step.request["url"] == "https://real.example.com/ping"


def test_relative_step_url_still_gets_the_environment_prefix(monkeypatch):
    sent = _record_sent(monkeypatch)
    runner = ApiCaseRunner(base_url="https://env.example.com/api/v1")
    step = runner._do_request({"name": "s", "method": "GET", "url": "/users"})

    assert step.status == "passed", step.error
    assert sent == ["https://env.example.com/api/v1/users"]


def test_step_path_without_leading_slash_does_not_glue(monkeypatch):
    """旧写法会发出 ``https://env.example.com/api/v1users``。"""
    sent = _record_sent(monkeypatch)
    runner = ApiCaseRunner(base_url="https://env.example.com/api/v1")
    runner._do_request({"name": "s", "method": "GET", "url": "users"})

    assert sent == ["https://env.example.com/api/v1/users"]
