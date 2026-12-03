import pytest

from app.api.v1.ai import (
    _clean_user_agent,
    _extract_remote_models,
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


def test_remote_base_rejects_cloud_metadata_endpoints():
    """SSRF 收口：base_url 指向云实例元数据端点必须被拒（拿不到实例 IAM 凭证）。
    自建网关走回环/私网，不占 link-local，所以下面的合法本地地址仍放行。"""
    for bad in (
        "http://169.254.169.254/latest/meta-data/",
        "http://169.254.169.254",
        "http://100.100.100.200/latest/meta-data",
        "http://metadata.google.internal/computeMetadata/v1/",
        "http://[fd00:ec2::254]/latest/meta-data",
    ):
        with pytest.raises(BadRequestError):
            _validated_remote_base(bad)

    # 一等场景不受影响：本机 / 内网自建网关照旧放行。
    assert _validated_remote_base("http://127.0.0.1:11434/v1") == "http://127.0.0.1:11434/v1"
    assert _validated_remote_base("http://192.168.1.10:8000/v1") == "http://192.168.1.10:8000/v1"
    assert _validated_remote_base("http://10.0.0.5:8080/v1") == "http://10.0.0.5:8080/v1"
    assert _validated_remote_base("https://api.openai.com/v1") == "https://api.openai.com/v1"
