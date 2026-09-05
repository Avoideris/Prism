"""SSE 出口的响应头契约。

流式端点的坏法很特殊：内容全对、就是不实时。用户看到的是一直「思考中」、最后
一次性刷屏，而单测、类型检查、接口文档全绿——因为攒批发生在中间层。已经踩过的
两处（Next 的 gzip、nginx 的 proxy_buffering）都只靠一个响应头字段挡住，所以这里
既钉字段值，也钉「每个 SSE 出口都用共用常量」——新加端点手写头就是又一次复发。
"""
from __future__ import annotations

import ast
from pathlib import Path

from app.core.sse import SSE_HEADERS

_API_DIR = Path(__file__).resolve().parents[1] / "app" / "api"


def test_cache_control_forbids_transforms():
    """no-transform 一掉，Next 的 compression 就会把整条流压成一坨。"""
    cache_control = SSE_HEADERS["Cache-Control"]
    directives = {d.strip() for d in cache_control.split(",")}
    assert "no-transform" in directives
    assert "no-cache" in directives  # 别让代理缓存流式响应
    assert SSE_HEADERS["X-Accel-Buffering"] == "no"


def _sse_streaming_calls() -> list[tuple[str, int, ast.Call]]:
    """扒出所有 media_type="text/event-stream" 的 StreamingResponse 调用。"""
    found: list[tuple[str, int, ast.Call]] = []
    for path in sorted(_API_DIR.rglob("*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call):
                continue
            name = node.func.attr if isinstance(node.func, ast.Attribute) else getattr(node.func, "id", "")
            if name != "StreamingResponse":
                continue
            media = next(
                (
                    kw.value.value
                    for kw in node.keywords
                    if kw.arg == "media_type" and isinstance(kw.value, ast.Constant)
                ),
                None,
            )
            if media == "text/event-stream":
                found.append((path.name, node.lineno, node))
    return found


def test_every_sse_endpoint_uses_the_shared_headers():
    calls = _sse_streaming_calls()
    # 现有出口：ai.chat 的统一对话流（响应体只是后台 run 的订阅者）、
    # ai 的重新挂流（切回页面补齐已产出的内容）、execution 的执行日志流。
    # 下限只用来确认"扫描器还在真的扫到东西"，端点增减时按实际数改，
    # 别把它当成"必须有几个流式端点"的业务约束。
    assert len(calls) >= 3, "没扫到 SSE 端点，说明这个守卫已经失效"
    offenders = []
    for filename, lineno, node in calls:
        headers = next((kw.value for kw in node.keywords if kw.arg == "headers"), None)
        if not isinstance(headers, ast.Name) or headers.id != "SSE_HEADERS":
            offenders.append(f"{filename}:{lineno}")
    assert offenders == [], (
        "这些 SSE 出口没用 app.core.sse.SSE_HEADERS，手写头会漏掉 no-transform/"
        f"X-Accel-Buffering，导致流被中间层攒批：{offenders}"
    )
