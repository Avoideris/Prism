"""出网 HTTP 的代理判定：本机/内网网关必须绕开系统代理。

为什么值得单测：这条 Bug 没有任何报错文本指向它。Windows 注册表里配了系统代理
（Clash 之类会写）时，httpx 的 `trust_env=True` 会把 `http://127.0.0.1:8799` 也交给
代理，用户拿到的是一句 `502 Bad Gateway`——502 里出现的还是目标地址，看着像目标服务
自己坏了。本机实测：8799 上什么都没起，httpx 依然收到 502（代理 7897 回的）。

标准库有 `urllib.request.proxy_bypass('127.0.0.1') is True` 这条规则，httpx 只认
`NO_PROXY` 环境变量，所以必须由我们自己判。
"""
from __future__ import annotations

import httpx
import pytest

from app.config import settings
from app.core.httpclient import (
    host_of,
    is_local_host,
    is_metadata_host,
    proxy_bypassed,
    trust_env_for,
)
from app.services import embedding as emb


@pytest.mark.parametrize(
    "url,host",
    [
        ("http://127.0.0.1:8799/v1", "127.0.0.1"),
        ("https://api.openai.com/v1", "api.openai.com"),
        ("api.deepseek.com/v1", "api.deepseek.com"),  # 无 scheme 也要认出来
        ("", ""),
        ("http://[::1]:11434/v1", "::1"),
    ],
)
def test_host_of(url: str, host: str) -> None:
    assert host_of(url) == host


@pytest.mark.parametrize(
    "host",
    ["127.0.0.1", "localhost", "::1", "192.168.1.9", "10.0.0.5", "172.16.3.4",
     "169.254.1.1", "gateway.local", "ollama.internal"],
)
def test_local_hosts(host: str) -> None:
    assert is_local_host(host)


@pytest.mark.parametrize("host", ["api.openai.com", "ai.hybgzs.com", "", "8.8.8.8"])
def test_public_hosts(host: str) -> None:
    assert not is_local_host(host)


@pytest.mark.parametrize(
    "host",
    ["169.254.169.254", "100.100.100.200", "metadata.google.internal", "metadata",
     "fd00:ec2::254", "169.254.1.1", "fe80::1"],
)
def test_metadata_hosts_blocked(host: str) -> None:
    assert is_metadata_host(host)


@pytest.mark.parametrize(
    "host",
    ["127.0.0.1", "192.168.1.9", "10.0.0.5", "172.16.3.4", "api.openai.com", "8.8.8.8", ""],
)
def test_non_metadata_hosts_allowed(host: str) -> None:
    # 本机 / 私网 / 公网都不是元数据端点：自建网关这一等场景不能被误伤。
    assert not is_metadata_host(host)


def test_trust_env_switch() -> None:
    # 自建网关直连；公网地址照旧读环境代理（用户配代理往往正是为了访问它们）
    assert trust_env_for("http://127.0.0.1:8799/v1") is False
    assert trust_env_for("http://192.168.1.9:11434/v1") is False
    assert trust_env_for("https://api.openai.com/v1") is True


@pytest.mark.parametrize(
    "raw,host,bypassed",
    [
        ("api.fengwind.com", "api.fengwind.com", True),
        # 条目宽进：完整地址、大小写、端口、多余空格与分隔符都要归一到主机名，
        # 否则配了却不生效——而这个开关本来就是为"没有错误文本指向的故障"准备的。
        ("https://api.fengwind.com/v1", "api.fengwind.com", True),
        ("API.FengWind.com", "api.fengwind.com", True),
        ("api.fengwind.com:8443", "api.fengwind.com", True),
        (" a.com , api.fengwind.com ;", "api.fengwind.com", True),
        (".fengwind.com", "api.fengwind.com", True),  # 点开头 = 所有子域
        (".fengwind.com", "gw.cn.fengwind.com", True),
        ("api.fengwind.com", "api.fengwind.com.evil.com", False),  # 不许前缀就算命中
        ("api.fengwind.com", "api.openai.com", False),
        ("", "api.fengwind.com", False),
        ("api.fengwind.com", "", False),
    ],
)
def test_proxy_bypass_hosts(monkeypatch, raw: str, host: str, bypassed: bool) -> None:
    monkeypatch.setattr(settings, "PROXY_BYPASS_HOSTS", raw)
    assert proxy_bypassed(host) is bypassed
    if host:
        assert trust_env_for(f"https://{host}/v1") is (not bypassed)


def test_proxy_bypass_does_not_touch_other_rules(monkeypatch) -> None:
    """白名单只加不减：列了一个主机，不能顺带改变别人的判定。

    真实事故形态是「代理坏了目标却好着」（实测 api.fengwind.com 走 Clash 必现
    TLSV1_ALERT_PROTOCOL_VERSION / 连接被掐，直连 3/3 返回 200）。修它的开关一旦
    顺手把其它上游也踢出代理，用户就会在另一个上游上重演一次同样难查的故障。
    """
    monkeypatch.setattr(settings, "PROXY_BYPASS_HOSTS", "api.fengwind.com")
    assert trust_env_for("https://api.fengwind.com/v1") is False  # 直连
    assert trust_env_for("https://api.openai.com/v1") is True  # 照旧走代理
    assert trust_env_for("https://api.justwoker.icu/v1") is True
    assert trust_env_for("http://127.0.0.1:8799/v1") is False  # 本机规则不受影响
    assert trust_env_for("http://192.168.1.9:11434/v1") is False

class _FakeResponse:
    status_code = 200

    def raise_for_status(self) -> None:
        return None

    def json(self) -> dict:
        return {"data": [{"index": 0, "embedding": [0.1, 0.2, 0.3]}]}


class _FakeClient:
    """记录构造参数的 httpx.Client 替身。"""

    seen: list[dict] = []

    def __init__(self, **kwargs) -> None:
        type(self).seen.append(kwargs)

    def __enter__(self) -> "_FakeClient":
        return self

    def __exit__(self, *exc) -> bool:
        return False

    def post(self, url: str, **kwargs) -> _FakeResponse:
        return _FakeResponse()


@pytest.mark.parametrize(
    # 不能叫 base_url：装了 pytest-base-url 插件，同名会被解析成它那个 session 级
    # fixture，整条参数化在 setup 阶段就 ScopeMismatch 报错，测试体根本不执行。
    "api_base,expected",
    [
        ("http://127.0.0.1:8799/v1", False),
        ("http://192.168.1.9:11434/v1", False),
        ("https://api.openai.com/v1", True),
    ],
)
def test_embed_remote_respects_local_direct(monkeypatch, api_base, expected) -> None:
    """向量化的远端调用必须按地址决定 trust_env。

    这是 §7.2「绑大模型配置做向量化」的落地前提：自建网关是本仓一等场景
    （`_validated_remote_base` 明确放行私网与回环），而向量化这条路一度用的是
    `httpx.post(...)`——默认 trust_env=True，本机网关必然 502。
    """
    _FakeClient.seen = []
    # embedding.py 里 httpx 是函数内 import，所以要打真 httpx 模块上的属性
    monkeypatch.setattr(httpx, "Client", _FakeClient)
    provider = emb.EmbeddingProvider(
        kind="remote", model="stub-embed", base_url=api_base, api_key="k"
    )
    vectors = emb._embed_remote_batch(provider, ["hello"])
    assert vectors == [[0.1, 0.2, 0.3]]
    assert len(_FakeClient.seen) == 1
    assert _FakeClient.seen[0]["trust_env"] is expected
