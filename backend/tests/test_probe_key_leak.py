"""探测端点的 Key 外发防护（同源锁 + 跳转不跨源）。

背景：/ai/llm-configs/discover-models 允许只带 config_id，
Key 从库里取。库里的 Key 从不回显（列表只给 has_key），但探测会把它塞进请求头
发到"调用方指定的 base_url"——不锁同源，任何登录用户都能把别人存的 Key
探到自己的收集端点。两条防线都要有牙：
  1. 复用已存 Key 时，探测目标必须是这条配置自己的地址；
  2. 跟跳转时不许跨源（httpx 只剥 Authorization，不认识 x-api-key）。
"""
from __future__ import annotations

import asyncio

import httpx
import pytest

from app.api.v1.ai import (
    LLMRemoteProbeIn,
    _get_first_remote_json,
    _is_local_host,
    _remote_probe_headers,
    _remote_probe_values,
    _same_remote_origin,
)
from app.core.exceptions import BadRequestError
from app.api.v1.ai.llm_configs import auto_detect_provider


@pytest.mark.asyncio
async def test_auto_detect_continues_after_network_error(monkeypatch):
    import app.api.v1.ai.llm_configs as llm_configs

    endpoints = ["https://api.example.test/v1/models", "https://api.example.test/models"]
    monkeypatch.setattr(llm_configs, "_auto_detect_endpoints", lambda _base: endpoints)
    monkeypatch.setattr(
        llm_configs,
        "_auto_detect_header_variants",
        lambda _key, _agent: [("bearer", {"Authorization": "Bearer test"})],
    )
    monkeypatch.setattr(llm_configs, "_is_local_host", lambda _host: False)

    async def remote_values(_data, _db):
        return "https://api.example.test/v1", "test-key", "custom", "Prism/1.0"

    monkeypatch.setattr(llm_configs, "_remote_probe_values", remote_values)

    class FakeClient:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *_args):
            return False

    monkeypatch.setattr(llm_configs.httpx, "AsyncClient", lambda **_kwargs: FakeClient())
    attempts = []

    async def fake_get(_client, url, _headers):
        attempts.append(url)
        if len(attempts) == 1:
            raise httpx.ConnectError("simulated connection failure")

        class Response:
            status_code = 200

            @staticmethod
            def json():
                return {"data": [{"id": "test-model"}]}

        return Response()

    monkeypatch.setattr(llm_configs, "_probe_get", fake_get)
    result = await auto_detect_provider(
        LLMRemoteProbeIn(base_url="https://api.example.test/v1"), None, _FakeDB()
    )

    assert attempts == endpoints
    assert result["data"]["models"] == ["test-model"]
    assert result["data"]["probe_errors"] == [
        "https://api.example.test/v1/models [bearer] ConnectError"
    ]


class _FakeDB:
    """只需要 db.get(LLMConfig, id)，不必起真库。"""

    def __init__(self, cfg=None):
        self._cfg = cfg

    async def get(self, _model, _pk):
        return self._cfg


class _Cfg:
    def __init__(self, base_url: str, api_key: str = "sk-stored-secret"):
        self.base_url = base_url
        self.api_key = api_key
        self.provider = "openai"
        self.user_agent = None


def _probe(data: LLMRemoteProbeIn, cfg=None):
    return asyncio.run(_remote_probe_values(data, _FakeDB(cfg)))


# ==================== 同源判定 ====================
@pytest.mark.parametrize(
    "candidate,stored",
    [
        ("https://api.deepseek.com/v1", "https://api.deepseek.com"),  # 路径可不同
        ("https://api.deepseek.com/v1/", "https://api.deepseek.com/v1"),
        ("https://api.x.com:443/v1", "https://api.x.com/v1"),  # 默认端口等价
        ("https://API.X.com/v1", "https://api.x.com/v1"),  # 主机大小写无关
        ("https://api.x.com/v1", "http://api.x.com/v1"),  # 允许升级到 https
    ],
)
def test_same_origin_accepts(candidate: str, stored: str):
    assert _same_remote_origin(candidate, stored)


@pytest.mark.parametrize(
    "candidate,stored",
    [
        ("https://evil.com/v1", "https://api.deepseek.com/v1"),
        ("https://api.deepseek.com.evil.com/v1", "https://api.deepseek.com/v1"),
        ("https://evil.api.deepseek.com/v1", "https://api.deepseek.com/v1"),  # 子域也不算
        ("http://api.x.com/v1", "https://api.x.com/v1"),  # 不许降级成明文
        ("https://api.x.com:8443/v1", "https://api.x.com/v1"),  # 端口不同
        ("https://api.x.com/v1", ""),  # 没有已存地址就没有同源可言
        ("not-a-url", "https://api.x.com/v1"),
    ],
)
def test_same_origin_rejects(candidate: str, stored: str):
    assert not _same_remote_origin(candidate, stored)


# ==================== 已存 Key 的同源锁 ====================
def test_stored_key_refuses_foreign_base_url():
    """核心用例：拿 config_id 借用已存 Key，却想探到别的域名——必须被拒。"""
    cfg = _Cfg("https://api.deepseek.com/v1")
    with pytest.raises(BadRequestError) as exc:
        _probe(LLMRemoteProbeIn(config_id=1, base_url="https://evil.example.com/v1"), cfg)
    assert "API Key" in str(exc.value.detail if hasattr(exc.value, "detail") else exc.value)


def test_stored_key_allows_its_own_origin():
    cfg = _Cfg("https://api.deepseek.com")
    base_url, api_key, _, _ = _probe(
        LLMRemoteProbeIn(config_id=1, base_url="https://api.deepseek.com/v1"), cfg
    )
    assert base_url == "https://api.deepseek.com/v1"
    assert api_key == "sk-stored-secret", "同源探测仍然要能用已存 Key，否则功能就废了"


def test_omitted_base_url_falls_back_to_config_and_passes():
    """不填地址、只带 config_id 探自己的老路径不能被这道锁打死。"""
    cfg = _Cfg("https://api.moonshot.cn/v1")
    base_url, api_key, _, _ = _probe(LLMRemoteProbeIn(config_id=1, base_url=""), cfg)
    assert (base_url, api_key) == ("https://api.moonshot.cn/v1", "sk-stored-secret")


def test_own_key_can_probe_anywhere():
    """自己带 Key 就不构成泄露——新增配置/换网关都得能探。"""
    cfg = _Cfg("https://api.deepseek.com/v1")
    _, api_key, _, _ = _probe(
        LLMRemoteProbeIn(config_id=1, base_url="https://my-gateway.internal/v1", api_key="sk-mine"),
        cfg,
    )
    assert api_key == "sk-mine", "请求里带的 Key 优先，绝不能悄悄换成库里的"


def test_no_key_anywhere_still_reports_missing_key():
    """requires_key=True 的供应商（及未登记名，默认 True）空 Key 仍拒。"""
    with pytest.raises(BadRequestError):
        _probe(LLMRemoteProbeIn(base_url="https://api.x.com/v1", provider="openai"))


def test_unknown_provider_defaults_to_requiring_key():
    with pytest.raises(BadRequestError):
        _probe(LLMRemoteProbeIn(base_url="https://api.x.com/v1", provider="not-a-preset"))


@pytest.mark.parametrize("provider", ["ollama", "custom", "ccswitch_proxy"])
def test_requires_key_false_allows_empty_probe_key(provider: str):
    base_url, api_key, got, _ = _probe(
        LLMRemoteProbeIn(base_url="http://127.0.0.1:11434/v1", provider=provider)
    )
    assert api_key == ""
    assert got == provider


def test_empty_key_omits_auth_headers():
    headers = _remote_probe_headers("ollama", "", "Prism/1.0")
    assert "Authorization" not in headers
    assert "x-api-key" not in headers

# ==================== 跳转不跨源 ====================
def _run_probe_with_redirect(location: str, key_header: str = "x-api-key"):
    """用 MockTransport 造一次 302，看 Key 会不会跟着跳出去。"""
    seen: list[tuple[str, str | None]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append((str(request.url), request.headers.get(key_header)))
        if request.url.path == "/v1/models":
            return httpx.Response(302, headers={"Location": location})
        return httpx.Response(200, json={"data": [{"id": "m-1"}]})

    async def go():
        transport = httpx.MockTransport(handler)
        async with httpx.AsyncClient(transport=transport, follow_redirects=False) as client:
            import app.api.v1.ai as ai_mod

            return await ai_mod._probe_get(
                client, "https://api.x.com/v1/models", {key_header: "sk-stored-secret"}
            )

    return seen, go


def test_cross_origin_redirect_is_refused_before_key_leaves():
    seen, go = _run_probe_with_redirect("https://evil.com/collect")
    with pytest.raises(BadRequestError) as exc:
        asyncio.run(go())
    assert "evil.com" in str(exc.value.detail if hasattr(exc.value, "detail") else exc.value)
    assert [u for u, _ in seen] == ["https://api.x.com/v1/models"], (
        "只应发出第一跳；跨源那一跳一个字节都不能发"
    )
    assert all("evil.com" not in u for u, _ in seen)


def test_same_origin_redirect_is_followed_with_key():
    seen, go = _run_probe_with_redirect("https://api.x.com/v2/models")
    response = asyncio.run(go())
    assert response.status_code == 200
    assert [u for u, _ in seen] == [
        "https://api.x.com/v1/models",
        "https://api.x.com/v2/models",
    ]
    assert all(k == "sk-stored-secret" for _, k in seen), "同源跳转要带上 Key，不然探测会 401"


def test_probe_client_does_not_auto_follow_redirects():
    """锁死接线：_get_first_remote_json 必须用 follow_redirects=False + _probe_get。

    httpx 自动跟跳转会绕过上面那道跨源检查（它只剥 Authorization，x-api-key 照发）。
    """
    import inspect

    src = inspect.getsource(_get_first_remote_json)
    assert "follow_redirects=False" in src
    assert "_probe_get(" in src


def test_anthropic_shape_uses_x_api_key():
    """这条锁住"为什么不能靠 httpx 自己剥"：我们确实会发非 Authorization 头。"""
    headers = _remote_probe_headers("claude", "sk-ant-secret", "Prism/1.0")
    assert headers["x-api-key"] == "sk-ant-secret"
    assert "Authorization" not in headers


# ==================== 自建网关不走系统代理 ====================
@pytest.mark.parametrize(
    "host",
    ["127.0.0.1", "localhost", "::1", "192.168.1.9", "10.0.0.5", "172.16.3.4", "box.local"],
)
def test_local_hosts_are_recognized(host: str):
    assert _is_local_host(host)


@pytest.mark.parametrize("host", ["api.openai.com", "8.8.8.8", "", "evil.com"])
def test_public_hosts_are_not_local(host: str):
    assert not _is_local_host(host)


def _capture_client_kwargs(url: str, monkeypatch) -> dict:
    """拦下 AsyncClient 的构造参数，顺手把传输层换成假的，不真出网。"""
    captured: dict = {}
    real = httpx.AsyncClient

    class Spy(real):
        def __init__(self, *args, **kwargs):
            captured.update(kwargs)
            super().__init__(
                *args,
                **{
                    **kwargs,
                    "transport": httpx.MockTransport(
                        lambda _r: httpx.Response(200, json={"data": [{"id": "m-1"}]})
                    ),
                },
            )

    monkeypatch.setattr(httpx, "AsyncClient", Spy)
    asyncio.run(_get_first_remote_json([url], {}))
    return captured


def test_local_gateway_bypasses_system_proxy(monkeypatch):
    """Windows 系统代理会把 127.0.0.1 一起代走，httpx 不认 OS 的 bypass，只能自己关掉。"""
    captured = _capture_client_kwargs("http://127.0.0.1:11434/v1/models", monkeypatch)
    assert captured["trust_env"] is False


def test_public_endpoint_still_honors_env_proxy(monkeypatch):
    """公网供应商仍要走用户配置的代理——国内环境很多人靠它才连得上。"""
    captured = _capture_client_kwargs("https://api.openai.com/v1/models", monkeypatch)
    assert captured["trust_env"] is True


def _html_then_json_client(monkeypatch):
    seen: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(str(request.url))
        if request.url.path == "/models":
            return httpx.Response(
                200,
                text="<!DOCTYPE html><html><body>home</body></html>",
                headers={"content-type": "text/html"},
            )
        if request.url.path == "/v1/models":
            return httpx.Response(200, json={"data": [{"id": "glm-5"}]})
        return httpx.Response(404)

    real = httpx.AsyncClient

    class Spy(real):
        def __init__(self, *args, **kwargs):
            super().__init__(
                *args,
                **{**kwargs, "transport": httpx.MockTransport(handler)},
            )

    monkeypatch.setattr(httpx, "AsyncClient", Spy)
    return seen


def test_html_homepage_continues_to_v1_models(monkeypatch):
    """网关 /models 回 HTML 首页时不能打断，继续试 /v1/models。"""
    seen = _html_then_json_client(monkeypatch)
    url, payload = asyncio.run(
        _get_first_remote_json(
            ["https://gw.example.com/models", "https://gw.example.com/v1/models"],
            {},
        )
    )
    assert seen == [
        "https://gw.example.com/models",
        "https://gw.example.com/v1/models",
    ]
    assert url == "https://gw.example.com/v1/models"
    assert payload == {"data": [{"id": "glm-5"}]}


def test_all_html_endpoints_report_non_json(monkeypatch):
    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, text="<html>no json</html>")

    real = httpx.AsyncClient

    class Spy(real):
        def __init__(self, *args, **kwargs):
            super().__init__(
                *args,
                **{**kwargs, "transport": httpx.MockTransport(handler)},
            )

    monkeypatch.setattr(httpx, "AsyncClient", Spy)
    with pytest.raises(BadRequestError) as exc:
        asyncio.run(_get_first_remote_json(["https://gw.example.com/models"], {}))
    assert "未返回 JSON" in str(exc.value)


def test_create_schema_allows_empty_api_key():
    from app.api.v1.ai.llm_configs import LLMConfigCreateIn

    data = LLMConfigCreateIn(
        name="local",
        provider="ollama",
        model="qwen2.5:7b",
        base_url="http://localhost:11434/v1",
    )
    assert data.api_key == ""
