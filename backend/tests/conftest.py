"""pytest 配置与 fixtures。"""
import pytest


@pytest.fixture
def sample_case() -> dict:
    return {
        "id": 1,
        "name": "示例接口",
        "method": "GET",
        "url": "/get",
        "request": {"headers": {}},
        "assertions": [{"type": "status_code", "expected": 200}],
        "extractors": [],
    }
