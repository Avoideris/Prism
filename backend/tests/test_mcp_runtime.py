import json

from app.services.mcp_runtime import (
    McpToolBinding,
    _decode_sse,
    _tool_result_text,
    tool_alias,
)


def test_tool_alias_is_stable_and_server_scoped():
    assert tool_alias(3, "weather/current") == tool_alias(3, "weather/current")
    assert tool_alias(3, "weather/current") != tool_alias(4, "weather/current")
    assert tool_alias(3, "weather/current").startswith("mcp_3_weather_current_")


def test_decode_sse_selects_matching_rpc_id():
    text = 'data: {"jsonrpc":"2.0","id":1,"result":{"a":1}}\n\n' \
        'data: {"jsonrpc":"2.0","id":2,"result":{"a":2}}\n\n'
    assert _decode_sse(text, 2)["result"] == {"a": 2}


def test_tool_result_collects_text_and_structured_content():
    text, is_error = _tool_result_text(
        {
            "content": [{"type": "text", "text": "ok"}],
            "structuredContent": {"value": 7},
            "isError": False,
        }
    )
    assert "ok" in text
    assert json.dumps({"value": 7}, ensure_ascii=False) in text
    assert is_error is False


def test_binding_exports_openai_function_schema():
    binding = McpToolBinding(
        alias="mcp_1_demo_abcd",
        server_id=1,
        server_name="demo",
        tool_name="demo",
        description="Demo tool",
        input_schema={"type": "object", "properties": {"q": {"type": "string"}}},
    )
    assert binding.as_openai_tool()["function"]["parameters"]["properties"]["q"]
