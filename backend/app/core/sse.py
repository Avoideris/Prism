"""SSE 响应头。所有 `text/event-stream` 出口共用这一份。

流式响应最怕中间层"帮忙攒批"：内容一样、时序全毁。用户看到的就是一直转圈、
最后一次性刷屏，分不清是在干活还是卡死。已知会攒的两处，各由一个字段挡住：

* ``no-transform``：Next 的服务端默认开 gzip（``compress: true``），`/api/v1/*`
  反代到后端的响应也会被压。zlib 是流式压缩器，攒够块或流结束才吐字节，于是
  几十帧 SSE 会在同一刻到达。实测同一条技能流：``Accept-Encoding: identity``
  时 22 个不同到达时刻、``gzip`` 时 1 个。``compression`` 中间件按 RFC 9111
  §5.2.2.6 遇 ``no-transform`` 就不压，这也顺带挡住上游 CDN 的同类改写。
* ``X-Accel-Buffering: no``：nginx 反代默认缓冲上游响应体。

新增 SSE 端点一律 ``headers=SSE_HEADERS``，别再手写——漏一个字段就是"功能都对、
就是不实时"，这类问题在单测里看不出来。由 tests/test_sse_headers.py 钉死。
"""
from __future__ import annotations

SSE_HEADERS: dict[str, str] = {
    "Cache-Control": "no-cache, no-transform",
    "X-Accel-Buffering": "no",
}

def sse(obj: dict) -> str:
    """把 dict 包成一条 SSE data 帧（帧格式单源在此：ai 流/chat_runs/perf_runs 共用）。"""
    import json

    return f"data: {json.dumps(obj, ensure_ascii=False)}\n\n"
