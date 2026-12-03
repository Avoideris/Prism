"""接口导入解析器单元测试。"""
import pytest

from app.services.importer import parse_curl, parse_openapi, detect_and_parse


def test_parse_curl_basic():
    curl = 'curl -X POST https://api.example.com/login -H "Content-Type: application/json" -d \'{"user":"admin"}\''
    result = parse_curl(curl)
    assert result["method"] == "POST"
    assert result["path"] == "https://api.example.com/login"
    assert result["headers"]["Content-Type"] == "application/json"
    assert result["body"] == {"user": "admin"}
    assert result["source"] == "curl"


def test_parse_curl_get_default():
    result = parse_curl("curl https://api.example.com/users")
    assert result["method"] == "GET"
    assert result["path"] == "https://api.example.com/users"


def test_parse_openapi():
    spec = {
        "paths": {
            "/users": {
                "get": {"summary": "列出用户", "tags": ["用户"]},
                "post": {"summary": "创建用户", "tags": ["用户"]},
            },
            "/orders": {"get": {"summary": "订单列表", "tags": ["订单"]}},
        }
    }
    apis = parse_openapi(spec)
    assert len(apis) == 3
    modules = {a["module"] for a in apis}
    assert modules == {"用户", "订单"}


def test_detect_and_parse_curl():
    apis = detect_and_parse("curl https://api.example.com/ping")
    assert len(apis) == 1
    assert apis[0]["method"] == "GET"


@pytest.mark.parametrize(
    ("content", "content_type"),
    [
        ("curl -X", "curl"),
        ('curl "https://api.example.com/ping', "curl"),
        ('{"item":[{"request":"bad"}]}', "postman"),
        ('{"paths":{"/x":{"get":"bad"}}}', "openapi"),
    ],
)
def test_malformed_import_returns_no_apis(content, content_type):
    assert detect_and_parse(content, content_type) == []
