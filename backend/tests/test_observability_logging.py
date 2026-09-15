"""结构化日志与请求链路（§1.12a · PRD `OBS-01`）。

改动前整个后端**没配置过 logging**：root 没有 handler，全仓只有一处 `logger.error`；
uvicorn 的 access log 是纯文本、且不带请求 id。这里锁住三件事：

  1. **结构化**：每条日志是 `k=v`（或 json），固定字段 + 事件自定义字段，可被机器解析；
  2. **上下文自动注入**：`request_id` / `user_id` / `trace_id` 不需要一路当参数传下去；
  3. **请求链路**：`X-Request-Id` 分配 / 沿用 / 回写，一次请求一行访问日志。

第 2 条最容易写错、也最容易**假绿**：改用 `BaseHTTPMiddleware` 时 `contextvars` 写不回
中间件（下游 app 跑在独立的 anyio 子任务里），于是访问日志**永远少一个 user_id**、
而 request_id 照样有 —— 看着正常，链路实际是断的。
`test_access_log_carries_user_id` 就是钉这一点的（变异：换 `BaseHTTPMiddleware` 必须红）。
"""
from __future__ import annotations

import io
import json
import logging
import re

import pytest
from fastapi import Depends, FastAPI
from fastapi.testclient import TestClient
from httpx import ASGITransport, AsyncClient

from app.core.exceptions import register_exception_handlers
from app.core.logging import (
    REQUEST_ID_HEADER,
    RequestContextMiddleware,
    StructuredFormatter,
    bind_trace,
    log_event,
    sanitize_request_id,
    setup_logging,
    trace_id_var,
    user_id_var,
)

_HANDLER_MARK = "_atp_structured_handler"


def parse_logfmt(line: str) -> dict[str, str]:
    """把一行 logfmt 拆回 dict（带引号的值按 JSON 解，与 `_render_value` 对称）。"""
    out: dict[str, str] = {}
    for key, raw in re.findall(r'([A-Za-z_][\w.]*)=("(?:[^"\\]|\\.)*"|\S*)', line):
        out[key] = json.loads(raw) if raw.startswith('"') else raw
    return out


def _drop_capturing_handlers() -> None:
    root = logging.getLogger()
    for handler in list(root.handlers):
        if getattr(handler, _HANDLER_MARK, False):
            root.removeHandler(handler)


@pytest.fixture
def captured() -> io.StringIO:
    """把结构化日志接进一个内存缓冲，用完**还原**（不是清空）root 上的 handler。

    为什么是还原而不是删掉：`app.main` 在导入期就装了一个结构化 handler
    （见 `test_observability_wiring.py`）。本夹具若直接摘掉它，那个文件的
    "导入期已装配"断言就会因为**前一个测试文件**而红 —— 实测踩过：
    两个文件单独跑都绿、合并跑才红。
    """
    buf = io.StringIO()
    root = logging.getLogger()
    saved = list(root.handlers)
    setup_logging(fmt="logfmt", level="INFO", stream=buf)
    try:
        yield buf
    finally:
        _drop_capturing_handlers()
        for handler in saved:
            if handler not in root.handlers:
                root.addHandler(handler)


async def _fake_auth() -> str:
    """模拟 `get_current_user_dep`：**async** 依赖里写上下文。

    本仓的 `get_current_user_dep` 是 `async def`，FastAPI 会在请求自己的 task 里 await 它，
    所以这里 `set()` 的值能被中间件读到。写成 `def`（同步）会被丢进线程池、
    写不回请求上下文 —— 那正是这个模块 docstring 里第二个坑。
    """
    user_id_var.set("42")
    return "u"


def _app() -> FastAPI:
    app = FastAPI()
    app.add_middleware(RequestContextMiddleware, skip_paths=["/health"])
    # 装真实的兜底处理器：500 是 ServerErrorMiddleware（中间件栈最外层）发的，
    # 它绕开本中间件的 send 包装，所以"500 也带 request id"这件事只能由
    # `core/exceptions.py` 从 `scope["state"]` 里读出来补上。不装就测不到那条路径。
    register_exception_handlers(app)

    @app.get("/ok")
    async def ok():
        return {"ok": True}

    @app.get("/health")
    async def health():
        return {"status": "ok"}

    @app.get("/whoami")
    async def whoami(_: str = Depends(_fake_auth)):
        return {"ok": True}

    @app.get("/boom")
    async def boom():
        raise RuntimeError("炸了")

    return app


def _client() -> TestClient:
    # raise_server_exceptions=False：ServerErrorMiddleware 发完 500 还会把异常重新抛出
    # （uvicorn 正是靠这一抛打堆栈）。默认 True 时异常会继续抛给测试，看不到响应。
    return TestClient(_app(), raise_server_exceptions=False)


def _access_lines(buf: io.StringIO) -> list[dict[str, str]]:
    return [
        parse_logfmt(line)
        for line in buf.getvalue().splitlines()
        if line.startswith("ts=") and "event=http.request" in line
    ]


# ── 链路：分配 / 沿用 / 回写 ────────────────────────────────────────────────


def test_response_carries_generated_request_id(captured):
    res = _client().get("/ok")
    rid = res.headers[REQUEST_ID_HEADER]
    assert re.fullmatch(r"[0-9a-f]{16}", rid), rid
    # 日志里那一行的 request_id 必须与响应头一致 —— 否则"给用户一个 id 让他去查日志"
    # 这件事就是假的（用户拿着 id 在日志里搜不到）。
    assert _access_lines(captured)[0]["request_id"] == rid


def test_inbound_request_id_is_reused(captured):
    """上游（网关 / 前端 / 另一个服务）传了 id 就沿用，才能跨系统串成一条链。"""
    res = _client().get("/ok", headers={REQUEST_ID_HEADER: "upstream-abc.1"})
    assert res.headers[REQUEST_ID_HEADER] == "upstream-abc.1"
    assert _access_lines(captured)[0]["request_id"] == "upstream-abc.1"


def test_malicious_request_id_is_dropped(captured):
    """入站 `X-Request-Id` 是请求方随手可填的字段，原样落日志 = 日志注入。

    这里刻意**不用 `\\n`** 当探针：httpx 自己就会拒收含换行的头，测不到中间件。
    用「空格」当探针更贴实际 —— 它能伪造出一个假的 `level=ERROR` 字段
    （logfmt 按空格分词），而且确实发得出去。
    """
    payload = "fake level=ERROR"
    res = _client().get("/ok", headers={REQUEST_ID_HEADER: payload})
    rid = res.headers[REQUEST_ID_HEADER]
    assert rid != payload
    assert re.fullmatch(r"[0-9a-f]{16}", rid), rid
    assert "level=ERROR" not in captured.getvalue()
    assert payload not in captured.getvalue()


def test_skip_path_still_gets_request_id(captured):
    """`/health` 不记访问日志（healthcheck 每几秒一次，会淹掉真请求），
    **但链路照样建立** —— 响应头必须有 id。跳过的是那一行日志，不是整条链路。"""
    res = _client().get("/health")
    assert res.status_code == 200
    assert re.fullmatch(r"[0-9a-f]{16}", res.headers[REQUEST_ID_HEADER])
    assert _access_lines(captured) == []


# ── 上下文注入（本条最容易假绿的地方）─────────────────────────────────────


def test_access_log_carries_user_id(captured):
    """**纯 ASGI 中间件的存在理由**：下游 async 依赖写的 contextvar 要能传回中间件。

    变异：把 `RequestContextMiddleware` 换成 `BaseHTTPMiddleware` 包装 → 本用例必红
    （user_id 丢），而其它用例仍然全绿 —— 这正是"看着正常、链路其实断了"的形状。
    """
    _client().get("/whoami")
    lines = _access_lines(captured)
    assert len(lines) == 1
    assert lines[0]["user_id"] == "42"
    assert lines[0]["path"] == "/whoami"


def test_user_id_does_not_leak_across_requests(captured):
    """同一进程连续两次请求，第二次没认证就不能带上前一次的用户（靠 finally 复位）。"""
    client = _client()
    client.get("/whoami")
    client.get("/ok")
    lines = _access_lines(captured)
    assert len(lines) == 2
    assert lines[0]["user_id"] == "42"
    assert "user_id" not in lines[1]


async def test_stale_user_id_from_the_calling_context_does_not_leak(captured):
    """**每请求清空 `user_id` 的那一行，只有这条能证。**

    上面那条测不出来：`TestClient` 的请求跑在 portal 自己的事件循环里，测试这边
    设的 contextvar **传不进去**，所以它证不了"进入请求时上下文已经带着上一个用户"。
    这里改用 `ASGITransport` 直连 —— 同一个 task，contextvar 必然传播。

    不写 `user_id_var.set("")` 的现场：一个未认证请求会顶着**上一个用户的名字**
    出现在访问日志里（`user_id` 字段是真的、人却是错的），比缺字段更坏。
    """
    transport = ASGITransport(app=_app())
    stale = user_id_var.set("42")
    try:
        async with AsyncClient(transport=transport, base_url="http://test") as client:
            res = await client.get("/ok")
        assert res.status_code == 200
    finally:
        user_id_var.reset(stale)

    line = _access_lines(captured)[0]
    assert "user_id" not in line, "未认证的请求带上了上下文里残留的用户"


def test_trace_id_is_injected_and_resettable(captured):
    """`trace_id` 用来把一段跨步骤的工作串起来（如一次执行任务的全过程）。"""
    assert trace_id_var.get() == ""
    token = bind_trace("exec-7")
    try:
        log_event(logging.getLogger("t"), logging.INFO, "exec.claim", record_id=7)
    finally:
        trace_id_var.reset(token)
    line = parse_logfmt(captured.getvalue().strip())
    assert line["trace_id"] == "exec-7"
    assert line["event"] == "exec.claim"
    assert line["record_id"] == "7"
    assert trace_id_var.get() == ""


# ── 结构化字段与格式 ────────────────────────────────────────────────────────


def test_access_log_fields_are_structured(captured):
    """访问日志必须是可解析的字段，不是一句拼好的中文 —— 否则做不了聚合与告警。"""
    _client().get("/ok")
    line = _access_lines(captured)[0]
    assert line["event"] == "http.request"
    assert line["level"] == "INFO"
    assert line["method"] == "GET"
    assert line["path"] == "/ok"
    assert line["status"] == "200"
    assert float(line["duration_ms"]) >= 0.0


def test_unhandled_exception_is_logged_with_500(captured):
    """炸掉的请求也要留一行访问日志，且状态是 500 —— 否则"这条请求进没进来"无从判断。

    更要紧的是**响应头也得有 id**：500 是 `ServerErrorMiddleware` 直接发的（中间件栈
    最外层），`RequestContextMiddleware` 的 send 包装根本看不到这次响应。
    本仓实测过这个缺口：id 只在日志里、响应上没有，用户拿着 500 页面无从对日志。
    """
    res = _client().get("/boom")
    assert res.status_code == 500
    rid = res.headers[REQUEST_ID_HEADER]
    assert re.fullmatch(r"[0-9a-f]{16}", rid), rid
    line = _access_lines(captured)[0]
    assert line["status"] == "500"
    # 两边必须是同一个 id，否则"拿 id 去查日志"这条路是断的
    assert line["request_id"] == rid


def test_logfmt_quotes_values_with_spaces(captured):
    log_event(logging.getLogger("t"), logging.WARNING, "odd", note="has space and = sign")
    line = captured.getvalue().strip()
    # 不引号包起来的话 logfmt 会被拆成 `note=has` + `space` + ...，整行没法解析
    assert 'note="has space and = sign"' in line
    assert parse_logfmt(line)["note"] == "has space and = sign"


def test_exception_text_is_not_inlined_into_logfmt_line():
    """堆栈跟在后面另起一行，不参与 logfmt 行 —— 塞进去会把整行撑爆且没法 grep。"""
    fmt = StructuredFormatter(fmt="logfmt")
    try:
        raise ValueError("boom")
    except ValueError:
        record = logging.LogRecord("t", logging.ERROR, __file__, 1, "failed", None, None)
        import sys

        record.exc_info = sys.exc_info()
    out = fmt.format(record)
    head, _, tail = out.partition("\n")
    assert "Traceback" not in head
    assert "ValueError: boom" in tail
    assert parse_logfmt(head)["event"] == "failed"


def test_json_format_is_one_object_per_line(captured):
    setup_logging(fmt="json", level="INFO", stream=captured)
    log_event(logging.getLogger("t"), logging.INFO, "http.request", status=204)
    raw = captured.getvalue().strip()
    assert "\n" not in raw
    data = json.loads(raw)
    assert data["event"] == "http.request"
    assert data["status"] == 204
    assert data["level"] == "INFO"


# ── 装配本身 ────────────────────────────────────────────────────────────────


def test_setup_logging_is_idempotent(captured):
    """会被调两次（导入期一次、lifespan 一次，后者用于压过 uvicorn 的配置）。

    不幂等的后果是**每条日志打两遍**。
    """
    setup_logging(fmt="logfmt", level="INFO", stream=captured)
    setup_logging(fmt="logfmt", level="INFO", stream=captured)
    marked = [h for h in logging.getLogger().handlers if getattr(h, _HANDLER_MARK, False)]
    assert len(marked) == 1
    log_event(logging.getLogger("t"), logging.INFO, "once")
    assert len([ln for ln in captured.getvalue().splitlines() if ln.startswith("ts=")]) == 1


def test_setup_logging_unifies_uvicorn_loggers(captured):
    """uvicorn 给自己的 logger 挂了 handler 且 `propagate=False`，记录冒不到 root，
    格式就统一不了。摘掉 handler 放行冒泡，并把 access 压到 WARNING
    —— 访问日志由本中间件统一打，不压掉就是一次请求两行、其中一行没有链路。

    **必须先模拟 uvicorn 的 LOGGING_CONFIG**：测试进程里 uvicorn 没在跑，
    那几个 logger 天生就是"无 handler + propagate=True"，不模拟的话
    前两条断言在**没有任何实现代码**时也成立 —— 那是假绿。
    """
    names = ("uvicorn", "uvicorn.error", "uvicorn.access")
    saved = {n: (list(logging.getLogger(n).handlers), logging.getLogger(n).propagate,
                 logging.getLogger(n).level) for n in names}
    for name in names:
        lg = logging.getLogger(name)
        lg.handlers = [logging.NullHandler()]
        lg.propagate = False
    logging.getLogger("uvicorn.access").setLevel(logging.INFO)
    try:
        setup_logging(fmt="logfmt", level="INFO", stream=captured)

        for name in names:
            lg = logging.getLogger(name)
            assert lg.handlers == [], name
            assert lg.propagate is True, name
        assert logging.getLogger("uvicorn.access").level >= logging.WARNING
        assert logging.getLogger("uvicorn").level <= logging.INFO

        # 真正的证明：uvicorn 的记录现在冒到了 root、被我们的 formatter 处理了
        logging.getLogger("uvicorn.error").info("startup complete")
        assert "logger=uvicorn.error" in captured.getvalue()
        # 含空格的值被引号包住（logfmt 要求），顺手也证了转义
        assert 'event="startup complete"' in captured.getvalue()
    finally:
        for name, (handlers, propagate, level) in saved.items():
            lg = logging.getLogger(name)
            lg.handlers = handlers
            lg.propagate = propagate
            lg.setLevel(level)


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("abc-123", "abc-123"),
        ("  padded.1_2  ", "padded.1_2"),
        ("bad id", ""),
        ("fake level=ERROR", ""),
        ("tab\there", ""),
        ("x" * 64, "x" * 64),
        ("x" * 65, ""),
        ("", ""),
        (None, ""),
        ("a" * 63 + "!", ""),
    ],
)
def test_sanitize_request_id(raw, expected):
    """白名单而不是黑名单：日志注入不只有换行（制表符、ANSI 转义都能搅乱一行）。"""
    assert sanitize_request_id(raw) == expected
