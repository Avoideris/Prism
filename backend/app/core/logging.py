"""结构化日志与请求链路（§1.12a · PRD `OBS-01`）。

## 为什么要有这个模块

改动前整个后端**没有配置过 logging**：root logger 没有 handler，全仓只有
`core/exceptions.py` 一处 `logger.error`；uvicorn 自带的 access log 是纯文本、且不带请求 id。
后果是 PRD「可观测性」那一行（统一日志、执行状态、报告来源、AI 候选尝试可追溯）里，
**第一件就没落地**：一次请求跨了 auth → service → runner 三个模块时，
日志里没有任何东西能把它们串成"同一次"。

## 三件事

1. **结构化输出**：`StructuredFormatter` 把每条记录渲染成 `logfmt` 或 `json`。
   固定字段 `ts` / `level` / `logger` / `event`，加上下文与事件自定义字段。
2. **上下文自动注入**：`request_id` / `user_id` / `trace_id` 存在 `contextvars` 里，
   formatter 自动读。**因此不需要**把 request_id 一路当参数传进 service 层。
3. **请求链路**：`RequestContextMiddleware` 给每个请求分配（或沿用上游传来的）
   request id，写进响应头 `X-Request-Id`，并在响应结束时打一行访问日志。

## 两个必须知道的坑

- **必须是纯 ASGI 中间件，不能用 `BaseHTTPMiddleware`**：后者把下游 app 丢进独立的
  anyio 子任务里跑，`contextvars` 的写入**传不回**中间件 —— 于是 `user_id`
  （由 `get_current_user_dep` 这个 async 依赖写入）永远是空的，日志里只有"有人访问了"
  却不知道是谁。纯 ASGI 中间件与下游同一个 task，contextvar 双向可见。
- **`user_id` 靠依赖写、中间件读**：中间件在 `await self.app(...)` **之后**才读
  contextvar，拿到的是本次请求最终认证出的用户。前提是认证依赖是 `async`
  （本仓 `get_current_user_dep` 是）；`def` 形式的依赖会被 FastAPI 丢进线程池，
  contextvar 写不回请求上下文。

## 安全：入站 `X-Request-Id` 必须清洗

这个头是请求方随手就能填的。原样写进日志等于开了**日志注入**（塞 `\n` 就能伪造整行
`level=ERROR`），原样回写到响应头还有**响应头注入**风险。`sanitize_request_id()`
只放行 `[A-Za-z0-9._-]`、截到 64 字符，不合格就丢弃并自己生成一个。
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

#: 当前用户名（§1.12b）。**刻意不在 `_CONTEXT_FIELDS` 里**：日志行只放 id
#: （id 是稳定主键，改名后仍对得上），而审计表要的是**当时的名字快照** ——
#: 用户改名或删号之后，那条审计记录仍得让人读得懂。两个消费者要的东西不同，
#: 所以同一个值在日志里不出现、在审计里落库。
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
    """清洗入站 `X-Request-Id`：不合格返回空串（调用方据此改用新生成的）。

    只放行 `[A-Za-z0-9._-]` 且长度 ≤64。**不能用"去掉换行"这种黑名单做法** ——
    日志注入不只有换行（`\\r`、制表符、ANSI 转义序列都能把一行搅乱），
    白名单是唯一稳的。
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
    """打一条结构化事件：`event` 是稳定的机器可读名字，`fields` 是它的字段。

    **事件名不要拼进变量**（`f"执行 {id} 失败"` 这种在日志系统里没法按事件聚合），
    变量一律走 `fields`。这样 `event=http.request status=500` 可以直接做告警规则。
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
        # 显式事件字段优先；`extra={"k": "v"}` 形式写的普通字段作为补充
        # （上游/第三方代码用标准 `extra=` 时不该被丢掉）。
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
    """装配 root logger。**幂等**：重复调用只替换自己那一个 handler。

    幂等是必须的 —— 这个方法会被调两次：一次在 `main` 导入期（覆盖导入期的日志），
    一次在 lifespan 启动时（此时 uvicorn 已经配好自己的 logging，后调的一次才压得住）。
    """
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

    # uvicorn 给自己的 logger 挂了 handler 且 `propagate=False`，记录根本冒不到 root，
    # 格式也就统一不了。摘掉它们、放行冒泡；再把 `uvicorn.access` 压到 WARNING ——
    # 访问日志由 RequestContextMiddleware 统一打（带 request_id），不压掉就是
    # 一次请求两行、其中一行没有链路。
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
        # user_id 每请求清空：同一 task 复用 context 时不会串上一个请求的用户。
        # `user_name_var` 同理 —— 它比 id 更危险，串了就是"字段真、人错"。
        user_token = user_id_var.set("")
        user_name_token = user_name_var.set("")
        # **同时写进 `scope["state"]`**（= `request.state`）。contextvar 只在"本中间件
        # 以内"可见，而 500 是由 `ServerErrorMiddleware` 处理的 —— 它在中间件栈的**更外层**
        # （Starlette 把它固定放在最外面，`add_middleware` 挤不进去），读不到这里的
        # contextvar。scope 是同一个对象，写这里两边都看得到，兜底异常处理器
        # （core/exceptions.py）才能把 id 回写到 500 响应头上。
        # 不写这一句的现场：恰恰是最需要 id 的 500 响应上没有 id。
        scope.setdefault("state", {})["request_id"] = request_id
        status_code = 500
        started = time.perf_counter()

        async def send_wrapper(message: Message) -> None:
            nonlocal status_code
            if message["type"] == "http.response.start":
                status_code = message["status"]
                # 用 `=` 而不是 `append`：兜底处理器可能已经写过同一个头
                # （见上面那段），append 会得到两个 X-Request-Id。
                MutableHeaders(scope=message)[REQUEST_ID_HEADER] = request_id
            await send(message)

        try:
            await self.app(scope, receive, send_wrapper)
        finally:
            duration_ms = round((time.perf_counter() - started) * 1000, 1)
            path = scope.get("path", "")
            if path not in self.skip_paths:
                # user_id 不显式传：formatter 从 contextvar 读，那里是
                # `get_current_user_dep` 刚写进去的值（见模块 docstring 第二个坑）。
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
