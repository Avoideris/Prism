"""上游报错要带响应体 + 探测认证头回退（黑与白连不上的两个真因）。

真实事故：一条中转网关配置（`https://ai.hybgzs.com/v1`）被存成 `provider=claude`，
于是 protocol=anthropic —— 认证头发 `x-api-key`、请求打 `/v1/messages`。而那台
one-hub 网关只认 `Authorization: Bearer`，`/v1/messages` 又转不到这个模型。结果：

  * 点「获取模型」→ 远端 401「无效的令牌」→ 用户以为 Key 错了，反复换 Key；
  * 对话 → 429/403，但 `raise_for_status()` 把响应体丢了，页面只剩
    「HTTPStatusError: Server error '429' for url ...」，指不到真因。

所以这里锁两件事：
  1. 4xx/5xx 一律把响应体带进错误文本（非流式与流式都要，流式必须先 aread）；
  2. 探测时认证被拒会换另一种认证头再试一次，并把"是形态选错、不是 Key 错"写进 auth_hint。
"""
from __future__ import annotations

import asyncio

import httpx
import pytest

from app.api.v1.ai import (
    LLMRemoteProbeIn,
    _call_llm,
    _call_llm_stream,
    _is_auth_failure,
    _is_bad_piece,
    _probe_header_variants,
    _raise_for_upstream,
    _UPSTREAM_DETAIL_LIMIT,
    _UpstreamHTTPError,
    discover_llm_models,
)
from app.core.exceptions import BadRequestError
from app.services import embedding as emb

# 网关真机回过的报错体，逐字照抄——测的就是"这段字要出现在用户看到的文本里"
BODY_NO_CHANNEL = (
    '{"error":{"code":"one_hub_error","message":"no available channels after '
    'filtering (group=svip model=z-ai/glm-5.2)"}}'
)
BODY_INVALID_AUTH = '{"code":"invalid_auth","message":"无效的令牌"}'


class _Cfg:
    """`_call_llm` 只碰这几个字段，不必起真 ORM 对象。"""

    def __init__(self, provider: str = "custom", base_url: str = "https://gw.example.com/v1"):
        self.provider = provider
        self.base_url = base_url
        self.api_key = "sk-test"
        self.model = "z-ai/glm-5.2"
        self.user_agent = None


def _mock_async_client(monkeypatch, handler):
    """把 httpx.AsyncClient 换成挂了 MockTransport 的子类，不真出网。"""
    real = httpx.AsyncClient

    class Spy(real):
        def __init__(self, *args, **kwargs):
            super().__init__(
                *args, **{**kwargs, "transport": httpx.MockTransport(handler)}
            )

    monkeypatch.setattr(httpx, "AsyncClient", Spy)


# ==================== _raise_for_upstream ====================
@pytest.mark.parametrize("status", [200, 201, 204, 302])
def test_success_and_redirect_pass_through(status: int):
    _raise_for_upstream(httpx.Response(status), "https://gw/x")  # 不抛即通过


def test_error_carries_status_url_and_body():
    with pytest.raises(_UpstreamHTTPError) as ei:
        _raise_for_upstream(httpx.Response(429, text=BODY_NO_CHANNEL), "https://gw/v1/messages")
    msg = str(ei.value)
    assert "HTTP 429" in msg
    assert "https://gw/v1/messages" in msg
    # 真因整段在里面：模型名 + 分组，拿去找网关方对账
    assert "no available channels" in msg
    assert "model=z-ai/glm-5.2" in msg


def test_error_body_whitespace_collapsed_and_truncated():
    with pytest.raises(_UpstreamHTTPError) as ei:
        _raise_for_upstream(httpx.Response(500, text="a\n  b\t c" + "x" * 2000), "https://gw/x")
    msg = str(ei.value)
    assert "a b cxxx" in msg  # 换行/制表折成单空格，日志里是一行
    assert len(msg) < _UPSTREAM_DETAIL_LIMIT + 200  # 上限之外的整段没跟进来


def test_explicit_body_wins_over_response_text():
    """流式场景：body 由调用方 aread 后传进来，不能再去读 resp.text。"""
    with pytest.raises(_UpstreamHTTPError) as ei:
        _raise_for_upstream(httpx.Response(403, text="ignored"), "https://gw/x", BODY_INVALID_AUTH)
    assert "invalid_auth" in str(ei.value)
    assert "ignored" not in str(ei.value)


def test_empty_body_still_reports_status():
    with pytest.raises(_UpstreamHTTPError) as ei:
        _raise_for_upstream(httpx.Response(502, text=""), "https://gw/x")
    assert "HTTP 502" in str(ei.value)


# ==================== 非流式对话 ====================
def test_call_llm_openai_surfaces_upstream_body(monkeypatch):
    _mock_async_client(monkeypatch, lambda _r: httpx.Response(429, text=BODY_NO_CHANNEL))
    out = asyncio.run(_call_llm(_Cfg(), [{"role": "user", "content": "hi"}]))
    assert "【模型调用失败】" in out
    assert "HTTP 429" in out
    assert "no available channels" in out
    # 不要再套一层类名：HTTPStatusError 那种"只有状态码"的文本正是这次要消掉的
    assert "HTTPStatusError" not in out


def test_call_llm_anthropic_surfaces_upstream_body(monkeypatch):
    """provider=claude 打中转网关就是这条路径：401 无效的令牌。"""
    _mock_async_client(monkeypatch, lambda _r: httpx.Response(401, text=BODY_INVALID_AUTH))
    out = asyncio.run(
        _call_llm(_Cfg(provider="claude"), [{"role": "user", "content": "hi"}])
    )
    assert "HTTP 401" in out
    assert "invalid_auth" in out


def test_call_llm_failure_text_still_triggers_failover():
    """故障转移靠这句判据识别失败，改了措辞不能把它带断。"""
    assert _is_bad_piece("【模型调用失败】上游返回 HTTP 429（https://gw/x）：boom")


# ==================== 流式对话 ====================
async def _collect_stream(cfg) -> str:
    return "".join(
        [piece async for piece in _call_llm_stream(cfg, [{"role": "user", "content": "hi"}])]
    )


def test_call_llm_stream_surfaces_upstream_body(monkeypatch):
    """流式的响应体得先 aread：直接读 .text 会抛 ResponseNotRead，把真因盖掉。"""
    _mock_async_client(monkeypatch, lambda _r: httpx.Response(429, text=BODY_NO_CHANNEL))
    out = asyncio.run(_collect_stream(_Cfg()))
    assert "HTTP 429" in out
    assert "no available channels" in out
    assert "ResponseNotRead" not in out


def test_call_llm_stream_anthropic_surfaces_upstream_body(monkeypatch):
    _mock_async_client(monkeypatch, lambda _r: httpx.Response(403, text=BODY_INVALID_AUTH))
    out = asyncio.run(_collect_stream(_Cfg(provider="claude")))
    assert "HTTP 403" in out
    assert "invalid_auth" in out


def test_call_llm_stream_success_unaffected(monkeypatch):
    body = 'data: {"choices":[{"delta":{"content":"你好"}}]}\n\ndata: [DONE]\n\n'
    _mock_async_client(monkeypatch, lambda _r: httpx.Response(200, text=body))
    assert asyncio.run(_collect_stream(_Cfg())) == "你好"


# ==================== 探测的认证头候选 ====================
def test_anthropic_preset_tries_x_api_key_then_bearer():
    variants = _probe_header_variants("claude", "sk-x", "Prism/1.0")
    assert [label for label, _ in variants] == ["x-api-key", "bearer"]
    assert variants[0][1]["x-api-key"] == "sk-x"
    assert variants[1][1]["Authorization"] == "Bearer sk-x"
    assert "x-api-key" not in variants[1][1]


def test_openai_preset_tries_bearer_then_x_api_key():
    variants = _probe_header_variants("custom", "sk-x", "Prism/1.0")
    assert [label for label, _ in variants] == ["bearer", "x-api-key"]
    assert variants[1][1]["x-api-key"] == "sk-x"
    assert variants[1][1]["anthropic-version"] == "2023-06-01"
    assert "Authorization" not in variants[1][1]


@pytest.mark.parametrize("msg,expected", [
    ("远端接口请求失败：HTTP 401，无效的令牌", True),
    ("远端接口请求失败：HTTP 403", True),
    ("远端接口请求失败：HTTP 500", False),
    ("远端 API 未提供兼容接口（https://gw/models: HTTP 404）", False),
    ("远端接口未返回 JSON 数据", False),
])
def test_only_auth_failures_are_retryable(msg: str, expected: bool):
    assert _is_auth_failure(msg) is expected


# ==================== discover-models 的换头重试 ====================
def _discover(monkeypatch, handler, provider: str):
    """直接调路由函数：config_id 为空时不碰 db，传 None 即可。"""
    _mock_async_client(monkeypatch, handler)
    return asyncio.run(
        discover_llm_models(
            LLMRemoteProbeIn(
                provider=provider, base_url="https://gw.example.com/v1", api_key="sk-test"
            ),
            None,
            None,
        )
    )


def test_bearer_fallback_recovers_models_and_names_the_real_cause(monkeypatch):
    """x-api-key 被拒、Bearer 通 —— 这正是黑与白的形态，要给出"改供应商"的指路。"""
    seen: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        if "x-api-key" in request.headers:
            seen.append("x-api-key")
            return httpx.Response(401, text=BODY_INVALID_AUTH)
        seen.append("bearer")
        return httpx.Response(200, json={"data": [{"id": "z-ai/glm-5.2"}]})

    data = _discover(monkeypatch, handler, "claude")["data"]
    assert data["models"] == ["z-ai/glm-5.2"]
    assert seen[0] == "x-api-key" and "bearer" in seen  # 先按预设发，被拒才换
    hint = data["auth_hint"]
    assert "认证字段" in hint and "bearer" in hint
    assert "自定义 OpenAI 兼容网关" in hint  # 光换头不够，对话还得换供应商


def test_no_hint_when_preset_shape_works(monkeypatch):
    data = _discover(
        monkeypatch,
        lambda _r: httpx.Response(200, json={"data": [{"id": "gpt-4o"}]}),
        "custom",
    )["data"]
    assert data["models"] == ["gpt-4o"]
    assert data["auth_hint"] == ""


def test_non_auth_failure_does_not_retry_other_header(monkeypatch):
    """500 换头再打一遍只会把同一个错报两遍，更难读。"""
    calls: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(str(request.url))
        return httpx.Response(500, text="boom")

    with pytest.raises(BadRequestError) as ei:
        _discover(monkeypatch, handler, "claude")
    assert len(calls) == 1
    assert "HTTP 500" in ei.value.message


def test_auth_failure_on_both_headers_reports_the_last_error(monkeypatch):
    """两种头都被拒：不再退，把认证失败原样报出（这才是真的 Key 错）。"""
    with pytest.raises(BadRequestError) as ei:
        _discover(monkeypatch, lambda _r: httpx.Response(401, text=BODY_INVALID_AUTH), "claude")
    assert "HTTP 401" in ei.value.message


# ==================== 向量化：同一个坑，同一套修法 ====================
def _mock_sync_client(monkeypatch, handler):
    real = httpx.Client

    class Spy(real):
        def __init__(self, *args, **kwargs):
            super().__init__(
                *args, **{**kwargs, "transport": httpx.MockTransport(handler)}
            )

    # embedding.py 里 httpx 是函数内 import，所以打真 httpx 模块上的属性
    monkeypatch.setattr(httpx, "Client", Spy)


def test_embedding_error_carries_upstream_body(monkeypatch):
    """向量化失败也曾只剩「HTTPStatusError: Client error '401'」，一样指不到真因。"""
    _mock_sync_client(monkeypatch, lambda _r: httpx.Response(401, text=BODY_INVALID_AUTH))
    provider = emb.EmbeddingProvider(
        kind="remote", model="text-embedding-3-small", base_url="https://gw/v1", api_key="k"
    )
    with pytest.raises(emb.EmbeddingError) as ei:
        emb.embed_batch(provider, ["随便一句"])
    msg = str(ei.value)
    assert "HTTP 401" in msg
    assert "invalid_auth" in msg
    # 不能被外层 except Exception 再包一层类名
    assert "EmbeddingError:" not in msg
