import pytest

from app.api.v1.ai import (
    _clean_user_agent,
    _extract_remote_models,
    _usage_summary,
    _usage_urls,
    _validated_remote_base,
)
from app.core.exceptions import BadRequestError


def test_extract_remote_models_accepts_openai_shape_and_deduplicates():
    payload = {
        "data": [
            {"id": "z-ai/glm-5.2"},
            {"model": "gpt-4o-mini"},
            {"id": "z-ai/glm-5.2"},
        ]
    }

    assert _extract_remote_models(payload) == ["gpt-4o-mini", "z-ai/glm-5.2"]


def test_remote_base_and_user_agent_validation():
    assert _validated_remote_base("https://api.example.com/v1/") == "https://api.example.com/v1"
    assert _clean_user_agent(" Prism Desktop/1.0 ") == "Prism Desktop/1.0"

    with pytest.raises(BadRequestError):
        _validated_remote_base("api.example.com/v1")
    with pytest.raises(BadRequestError):
        _clean_user_agent("Prism\r\nX-Test: injected")


def test_usage_adapter_and_summary():
    assert _usage_urls("https://api.deepseek.com/v1", "deepseek") == [
        "https://api.deepseek.com/user/balance"
    ]
    assert _usage_summary(
        {"data": {"balance": 12.5, "currency": "USD", "ignored": "value"}}
    ) == {"balance": 12.5, "currency": "USD"}
