"""§3.1「按用户输入反查供应商」的匹配语义锁定。

基线要求：用户只填 base_url / api_key / api 格式 / 认证字段，平台据此匹配并套用供应商预设，
匹配不到按 OpenAI 兼容通用形态兜底。前端两个形态下拉（认证字段 / API 格式）就是喂给它的输入，
所以这里把优先级和兜底逐条钉住——任何一条松动都会让下拉变回摆设。
"""
from __future__ import annotations

import asyncio

from app.api.v1.ai import (
    LLM_PROVIDER_PRESETS,
    ProviderMatchIn,
    match_provider,
    match_provider_by_input,
)


def test_base_url_domain_wins_over_everything():
    """域名是最可靠证据：即使形态填的是 Anthropic 那套，也按域名判 deepseek。"""
    m = match_provider_by_input(
        base_url="https://api.deepseek.com/v1",
        auth_header="x-api-key",
        api_format="v1/messages",
    )
    assert m["value"] == "deepseek"
    assert m["matched_by"] == "base_url"


def test_subdomain_of_preset_host_still_matches():
    m = match_provider_by_input(base_url="https://gateway.api.openai.com")
    assert m["value"] == "openai" and m["matched_by"] == "base_url"


def test_api_key_prefix_fingerprints_anthropic():
    """sk-ant- 是 Anthropic 官方 Key 形态：只填 Key 也该认出来（api_key 是基线四输入之一）。"""
    m = match_provider_by_input(api_key="sk-ant-api03-xxxx")
    assert m["value"] == "claude"
    assert m["protocol"] == "anthropic"
    assert m["matched_by"] == "api_key"


def test_generic_sk_key_does_not_fingerprint():
    """sk- 开头是 OpenAI/DeepSeek/Kimi 共用形态，不能拿它乱认。"""
    m = match_provider_by_input(api_key="sk-proj-xxxx")
    assert m["matched_by"] == "fallback"


def test_auth_header_and_api_format_jointly_match():
    """两个形态输入联合命中——这正是前端两个下拉存在的意义。"""
    m = match_provider_by_input(auth_header="x-api-key", api_format="v1/messages")
    assert m["value"] == "claude" and m["matched_by"] == "auth+format"


def test_single_distinctive_auth_header_matches():
    m = match_provider_by_input(auth_header="x-api-key")
    assert m["value"] == "claude" and m["matched_by"] == "auth_header"


def test_single_distinctive_api_format_matches():
    m = match_provider_by_input(api_format="v1/messages")
    assert m["value"] == "claude" and m["matched_by"] == "api_format"


def test_too_generic_shape_falls_back_to_openai_compatible():
    """bearer + chat/completions 是绝大多数供应商的共同形态，不该瞎猜某一家。"""
    m = match_provider_by_input(auth_header="bearer", api_format="chat/completions")
    assert m["value"] == "custom"
    assert m["protocol"] == "openai"
    assert m["matched_by"] == "fallback"


def test_empty_input_falls_back():
    m = match_provider_by_input()
    assert m["matched_by"] == "fallback" and m["protocol"] == "openai"


def test_unknown_gateway_url_falls_back_without_crashing():
    m = match_provider_by_input(base_url="http://192.168.1.9:8000/v1", auth_header="bearer")
    assert m["value"] == "custom" and m["matched_by"] == "fallback"


def test_every_preset_declares_both_shape_fields():
    """前端下拉的值域直接来自预设：漏字段就等于下拉少选项，必须全量声明。"""
    for p in LLM_PROVIDER_PRESETS:
        assert p.get("auth_header"), p["value"]
        assert p.get("api_format"), p["value"]


def test_endpoint_forwards_all_four_inputs():
    """接线锁：端点必须把四个输入原样转给匹配函数。

    本仓的老毛病是"字段有、调用方不传"（死代码型偏移）。这里只填形态两项、
    故意不填 base_url——端点若漏传 auth_header/api_format 就只会得到 fallback。
    """
    out = asyncio.run(
        match_provider(
            ProviderMatchIn(auth_header="x-api-key", api_format="v1/messages"), None
        )
    )
    assert out["data"]["value"] == "claude"
    assert out["data"]["matched_by"] == "auth+format"

    keyed = asyncio.run(match_provider(ProviderMatchIn(api_key="sk-ant-x"), None))
    assert keyed["data"]["matched_by"] == "api_key"
