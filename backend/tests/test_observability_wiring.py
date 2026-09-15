"""可观测性的**装配**（§1.12a）：真 app 上这几根线有没有接对。

单元测试（`test_observability_logging.py`）用的是自己搭的小 app —— 它能证明
"中间件/格式/清洗逻辑本身对"，但证明不了"真 app 把它们接上了"。接线恰恰是最容易漏的：
中间件忘注册、注册顺序反了、`skip_paths` 没从配置读、`setup_logging` 只在测试里调过。
所以这里对**真 app**（`app.main:app`）反查一次。

`/health` 与不存在的路径都不碰数据库，因此这里不需要 lifespan（`TestClient` 不用
`with` 就不会跑 lifespan）。
"""
from __future__ import annotations

import io
import logging
import re

import pytest
from fastapi.testclient import TestClient
from starlette.middleware import Middleware

from app.config import settings
from app.core.logging import (
    REQUEST_ID_HEADER,
    RequestContextMiddleware,
    setup_logging,
)
from app.main import app

_HANDLER_MARK = "_atp_structured_handler"


def _registered() -> Middleware:
    found = [
        mw
        for mw in app.user_middleware
        if getattr(mw, "cls", None) is RequestContextMiddleware
    ]
    assert found, "RequestContextMiddleware 没注册到真 app 上（访问日志与 X-Request-Id 全都会没有）"
    return found[0]


def test_middleware_is_registered_and_reads_skip_paths_from_settings():
    mw = _registered()
    skip = [p.strip() for p in settings.LOG_ACCESS_SKIP_PATHS.split(",") if p.strip()]
    assert mw.kwargs.get("skip_paths") == skip
    # 默认必须跳 /health：compose 的 healthcheck 每几秒一次，不跳会把真请求淹掉
    assert "/health" in skip


def test_request_context_middleware_is_outermost():
    """必须排在最外层，才能给**所有**响应（含 CORS 预检短路的那种）加上响应头。

    `add_middleware` 是往栈顶插的，所以列表里第一个就是最外层。
    """
    assert getattr(app.user_middleware[0], "cls", None) is RequestContextMiddleware


@pytest.fixture
def captured() -> io.StringIO:
    buf = io.StringIO()
    root = logging.getLogger()
    saved = list(root.handlers)
    setup_logging(fmt="logfmt", level="INFO", stream=buf)
    try:
        yield buf
    finally:
        for handler in list(root.handlers):
            if getattr(handler, _HANDLER_MARK, False):
                root.removeHandler(handler)
        for handler in saved:
            if handler not in root.handlers:
                root.addHandler(handler)


def test_real_app_assigns_request_id_even_on_a_skipped_path(captured):
    """`/health` 不记访问日志，但**链路照样建立**：响应头必须有 id。

    这条是在真 app 上验的 —— 小 app 验过不代表真 app 的 `skip_paths` 配对了。
    """
    res = TestClient(app).get("/health")
    assert res.status_code == 200
    assert re.fullmatch(r"[0-9a-f]{16}", res.headers[REQUEST_ID_HEADER])


def test_real_app_logs_a_structured_access_line(captured):
    """真 app 上一次 404 也要留一行可解析的访问日志（含 method/path/status）。"""
    res = TestClient(app).get("/definitely-not-a-route")
    assert res.status_code == 404
    lines = [
        line
        for line in captured.getvalue().splitlines()
        if "event=http.request" in line
    ]
    assert len(lines) == 1, captured.getvalue()
    assert "path=/definitely-not-a-route" in lines[0]
    assert "status=404" in lines[0]
    assert f"request_id={res.headers[REQUEST_ID_HEADER]}" in lines[0]


def test_uvicorn_access_log_is_suppressed_so_there_is_exactly_one_stream(captured):
    """不压掉 uvicorn.access 就是一次请求两行，其中一行没有 request_id
    —— 「统一日志」会退化成"两份日志拼在一起"。"""
    assert logging.getLogger("uvicorn.access").level >= logging.WARNING
    assert logging.getLogger("uvicorn.access").propagate is True


def test_setup_logging_already_ran_at_import_time():
    """`app.main` 在导入期就装配了结构化日志 —— 覆盖"导入期 → lifespan 之间"
    那段（否则启动早期的日志没有格式，而启动日志正是排障时最先看的东西）。"""
    marked = [h for h in logging.getLogger().handlers if getattr(h, _HANDLER_MARK, False)]
    assert marked, "导入 app.main 之后 root 上仍没有结构化 handler"
