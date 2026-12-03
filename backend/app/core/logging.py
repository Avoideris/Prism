"""结构化日志与请求链路（§1.12a · PRD `OBS-01`）。

三件事：
1. 结构化输出：StructuredFormatter 把每条记录渲染成 logfmt 或 json，固定字段 ts/level/logger/event。
2. 上下文自动注入：request_id/user_id/trace_id 存 contextvars，formatter 自动读，无需一路传参。
3. 请求链路：RequestContextMiddleware 分配/沿用 request id，写响应头 X-Request-Id，响应时打访问日志。

两个坑：
- 必须是纯 ASGI 中间件，不能用 BaseHTTPMiddleware：后者把下游丢进独立 anyio 子任务，
  contextvar 写入传不回，user_id 永远为空。纯 ASGI 与下游同 task，contextvar 双向可见。
- user_id 靠依赖写、中间件在 await self.app 之后读；前提是认证依赖是 async（def 会被丢进线程池写不回）。

入站 X-Request-Id 必须清洗：原样写日志/响应头会开日志注入/响应头注入。sanitize_request_id
只放行 [A-Za-z0-9._-]、截到 64 字符。
"""
from __future__ import annotations

import json
import logging
import re
import sys
import time
import uuid
from contextvars import ContextVar, Token
from typing import Any, Iterable

from starlette.datastructures import Headers, MutableHeaders
from starlette.types import ASGIApp, Message, Receive, Scope, Send

__all__ = [
    "FIELDS_ATTR",
    "REQUEST_ID_HEADER",
    "RequestContextMiddleware",
    "StructuredFormatter",
    "bind_trace",
    "current_context",
    "log_event",
    "new_request_id",
    "sanitize_request_id",
    "setup_logging",
    "unbind_trace",
    "user_id_var",
    "user_name_var",
]

REQUEST_ID_HEADER = "X-Request-Id"

# ── 上下文变量 ──────────────────────────────────────────────────────────────
# 三个都默认空串而不是 None：空串在 formatter 里直接跳过，省掉一堆 `is not None`。
request_id_var: ContextVar[str] = ContextVar("atp_request_id", default="")
user_id_var: ContextVar[str] = ContextVar("atp_user_id", default="")
trace_id_var: ContextVar[str] = ContextVar("atp_trace_id", default="")

#: 当前用户名（§1.12b）。不在 _CONTEXT_FIELDS 里：日志行只放 id，审计表要当时的名字快照。
user_name_var: ContextVar[str] = ContextVar("atp_user_name", default="")

_CONTEXT_FIELDS: tuple[tuple[str, ContextVar[str]], ...] = (
    ("request_id", request_id_var),
    ("user_id", user_id_var),
    ("trace_id", trace_id_var),
)

# 事件自定义字段挂在这个 record 属性上，见 `log_event`。
FIELDS_ATTR = "atp_fields"

# `logging.LogRecord` 自带的键，渲染时要排掉，否则每条日志都会带上路径/行号/线程号。
_RESERVED = frozenset(
    {
        "args", "asctime", "created", "exc_info", "exc_text", "filename", "funcName",
        "levelname", "levelno", "lineno", "message", "module", "msecs", "msg", "name",
        "pathname", "process", "processName", "relativeCreated", "stack_info",
        "taskName", "thread", "threadName",
    }
)

_ID_OK = re.compile(r"^[A-Za-z0-9._-]{1,64}$")


def new_request_id() -> str:
    """生成请求 id（16 位十六进制，够区分且不刷屏）。"""
    return uuid.uuid4().hex[:16]


def sanitize_request_id(raw: str | None) -> str:
    """清洗入站 X-Request-Id：不合格返回空串（调用方据此改用新生成的）。

    只放行 [A-Za-z0-9._-] 且长度 ≤64。用白名单而非"去换行"黑名单：注入手段不止换行。
    """
    if not raw:
        return ""
    raw = raw.strip()
    return raw if _ID_OK.match(raw) else ""


def current_context() -> dict[str, str]:
    """当前上下文（只含非空项）。测试与排障用。"""
    return {name: var.get() for name, var in _CONTEXT_FIELDS if var.get()}


def bind_trace(trace_id: str) -> Token[str]:
    """把一段工作绑到同一个 trace 上（如一次执行任务的全过程）。

    返回 `ContextVar` 的 token，调用方在 `finally` 里交给 `unbind_trace` 复位。
    """
    return trace_id_var.set(trace_id)


def unbind_trace(token: Token[str]) -> None:
    """`bind_trace` 的对称操作（放在这里，免得调用方为了复位再去 import 内部变量）。"""
    trace_id_var.reset(token)


def log_event(logger: logging.Logger, level: int, event: str, **fields: Any) -> None:
    """打一条结构化事件：event 是稳定的机器可读名字，fields 是它的字段。

    事件名别拼进变量（无法按事件聚合），变量一律走 fields，便于做告警规则。
    """
    logger.log(level, event, extra={FIELDS_ATTR: fields})


def _render_value(value: Any) -> str:
    if value is None:
        return ""
    text = value if isinstance(value, str) else str(value)
    if text == "" or any(ch in text for ch in ' ="'):
        return json.dumps(text, ensure_ascii=False)
    return text


class StructuredFormatter(logging.Formatter):
    """把 `LogRecord` 渲染成 `logfmt` 或 `json`。"""

    def __init__(self, *, fmt: str = "logfmt") -> None:
        super().__init__()
        self.fmt = "json" if fmt == "json" else "logfmt"

    def payload(self, record: logging.LogRecord) -> dict[str, Any]:
        out: dict[str, Any] = {
            "ts": self.formatTime(record, "%Y-%m-%dT%H:%M:%S%z"),
            "level": record.levelname,
            "logger": record.name,
        }
        for name, var in _CONTEXT_FIELDS:
            value = var.get()
            if value:
                out[name] = value
        out["event"] = record.getMessage()
        # 显式事件字段优先；标准 extra= 写的普通字段作为补充。
        for key, value in getattr(record, FIELDS_ATTR, {}).items():
            out[key] = value
        for key, value in record.__dict__.items():
            if key in _RESERVED or key == FIELDS_ATTR or key.startswith("_"):
                continue
            out.setdefault(key, value)
        if record.exc_info:
            out["exc"] = self.formatException(record.exc_info)
        elif record.exc_text:
            out["exc"] = record.exc_text
        return out

    def format(self, record: logging.LogRecord) -> str:
        data = self.payload(record)
        if self.fmt == "json":
            return json.dumps(data, ensure_ascii=False, default=str)

        exc = data.pop("exc", None)
        line = " ".join(f"{k}={_render_value(v)}" for k, v in data.items())
        # 堆栈跟在后面、不参与 logfmt 行 —— 塞进去会把整行撑爆且没法 grep。
        return f"{line}\n{exc}" if exc else line


_HANDLER_MARK = "_atp_structured_handler"


def setup_logging(
    *,
    fmt: str | None = None,
    level: str | None = None,
    stream: Any = None,
) -> logging.Logger:
    """装配 root logger。幂等：重复调用只替换自己那一个 handler（会被 main 导入期与 lifespan 各调一次）。"""
    from app.config import get_settings

    settings = get_settings()
    handler = logging.StreamHandler(stream if stream is not None else sys.stderr)
    setattr(handler, _HANDLER_MARK, True)
    handler.setFormatter(StructuredFormatter(fmt=fmt or settings.LOG_FORMAT))

    root = logging.getLogger()
    for existing in list(root.handlers):
        if getattr(existing, _HANDLER_MARK, False):
            root.removeHandler(existing)
    root.addHandler(handler)
    root.setLevel((level or settings.LOG_LEVEL).upper())

    # uvicorn 自己的 logger 挂了 handler 且 propagate=False，冒不到 root。摘掉、放行冒泡；
    # uvicorn.access 压到 WARNING：访问日志由 RequestContextMiddleware 统一打（带 request_id）。
    for name in ("uvicorn", "uvicorn.error", "uvicorn.access"):
        lg = logging.getLogger(name)
        lg.handlers = []
        lg.propagate = True
    logging.getLogger("uvicorn.access").setLevel(logging.WARNING)
    return root


class RequestContextMiddleware:
    """纯 ASGI 的请求链路中间件（为什么不能用 `BaseHTTPMiddleware` 见模块 docstring）。

    做三件事：分配/沿用 request id → 写进响应头 → 响应结束时打一行访问日志。
    """

    def __init__(
        self,
        app: ASGIApp,
        *,
        skip_paths: Iterable[str] = (),
        logger_name: str = "atp.access",
    ) -> None:
        self.app = app
        self.skip_paths = tuple(skip_paths)
        self.logger = logging.getLogger(logger_name)

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        # websocket / lifespan 不走这条（它们没有 method/status）。
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        incoming = Headers(scope=scope).get("x-request-id", "")
        request_id = sanitize_request_id(incoming) or new_request_id()
        request_token = request_id_var.set(request_id)
        # user_id/user_name 每请求清空：同一 task 复用 context 时不串上一个请求的用户。
        user_token = user_id_var.set("")
        user_name_token = user_name_var.set("")
        # 同时写进 scope["state"]（= request.state）：contextvar 只在本中间件内可见，而 500 由
        # 更外层的 ServerErrorMiddleware 处理，读不到。写 scope 让兜底处理器能把 id 回写 500 响应头。
        scope.setdefault("state", {})["request_id"] = request_id
        status_code = 500
        started = time.perf_counter()

        async def send_wrapper(message: Message) -> None:
            nonlocal status_code
            if message["type"] == "http.response.start":
                status_code = message["status"]
                # 用 = 而非 append：兜底处理器可能已写过同一个头，append 会得到两个。
                MutableHeaders(scope=message)[REQUEST_ID_HEADER] = request_id
            await send(message)

        try:
            await self.app(scope, receive, send_wrapper)
        finally:
            duration_ms = round((time.perf_counter() - started) * 1000, 1)
            path = scope.get("path", "")
            if path not in self.skip_paths:
                # user_id 不显式传：formatter 从 contextvar 读（get_current_user_dep 刚写的值）。
                log_event(
                    self.logger,
                    logging.INFO,
                    "http.request",
                    method=scope.get("method", ""),
                    path=path,
                    status=status_code,
                    duration_ms=duration_ms,
                )
            user_name_var.reset(user_name_token)
            user_id_var.reset(user_token)
            request_id_var.reset(request_token)
