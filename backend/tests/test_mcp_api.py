import pytest
from pydantic import ValidationError

from app.api.v1.ai.mcp import McpServerIn
from app.services.mcp_credentials import normalize_headers


def test_mcp_timeout_is_bounded():
    with pytest.raises(ValidationError):
        McpServerIn(name="x", url="https://example.com/mcp", timeout_seconds=121)


def test_mcp_header_rejects_newline_injection():
    with pytest.raises(ValueError):
        normalize_headers({"Authorization": "Bearer ok\r\nX-Evil: 1"})


def test_mcp_server_defaults_to_streamable_http():
    data = McpServerIn(name="x", url="https://example.com/mcp")
    assert data.transport == "streamable_http"
    assert data.verify_tls is True
