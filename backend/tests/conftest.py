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
        # 提取器不在用例上（§5.35 单源，只认接口资产那份）——这里刻意不放 extractors。
    }
