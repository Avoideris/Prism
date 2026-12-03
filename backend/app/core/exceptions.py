"""自定义异常与统一异常处理。"""
import logging

from fastapi import FastAPI, Request, status
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse

from app.core.logging import REQUEST_ID_HEADER, log_event

logger = logging.getLogger(__name__)


class AppException(Exception):
    """业务异常基类。"""

    def __init__(self, message: str, code: int = 400):
        self.message = message
        self.code = code
        super().__init__(message)


class BadRequestError(AppException):
    def __init__(self, message: str = "请求参数有误"):
        super().__init__(message, code=400)


class NotFoundError(AppException):
    def __init__(self, message: str = "资源不存在"):
        super().__init__(message, code=404)


class UnauthorizedError(AppException):
    def __init__(self, message: str = "未认证或凭证失效"):
        super().__init__(message, code=401)


class ForbiddenError(AppException):
    def __init__(self, message: str = "无权限访问"):
        super().__init__(message, code=403)

class TooManyRequestsError(AppException):
    """429。登录限流用：message 里带上还需等待多久，否则前端只能干等。"""

    def __init__(self, message: str = "请求过于频繁，请稍后再试"):
        super().__init__(message, code=429)


class ConflictError(AppException):
    def __init__(self, message: str = "资源冲突"):
        super().__init__(message, code=409)


# 字段名 → 中文标签。校验失败回给前端的是人话，不是 email/username 这种内部字段名。
_FIELD_LABELS = {
    "email": "邮箱",
    "username": "用户名",
    "password": "密码",
    "old_password": "原密码",
    "new_password": "新密码",
    "nickname": "昵称",
    "name": "名称",
    "code": "编码",
    "title": "标题",
    "path": "路径",
    "role_ids": "角色",
    "is_active": "启用状态",
}


def _field_label(loc: object) -> str:
    """从 pydantic 的 loc 里取最后一个业务字段名，翻成中文。"""
    if isinstance(loc, (list, tuple)):
        for part in reversed(loc):
            if isinstance(part, str) and part not in ("body", "query", "path", "header"):
                return _FIELD_LABELS.get(part, part)
    return "参数"


def _friendly_validation_message(errors: object) -> str:
    """把 pydantic 的错误列表压成一句给用户看的中文。

    前端 apiErrorMessage 先取 message，所以这里必须是人话。原来的固定文案
    "参数校验失败" 把"哪个字段、错在哪"全丢了，用户只能看到一个没有信息量的红条
    （例如邮箱填 111，只回"参数校验失败"，不知道该改哪儿）。
    """
    if not isinstance(errors, list):
        return "参数校验失败"
    parts: list[str] = []
    for err in errors:
        if not isinstance(err, dict):
            continue
        label = _field_label(err.get("loc"))
        etype = str(err.get("type") or "")
        msg = str(err.get("msg") or "").lower()
        if etype in {"password_too_long", "password_encoding"}:
            text = f"{label}{err['msg']}"
        elif "email" in msg or "email" in etype:
            text = f"{label}格式有误"
        elif etype == "missing":
            text = f"{label}不能为空"
        elif "too_short" in etype:
            text = f"{label}长度不足"
        elif "too_long" in etype:
            text = f"{label}长度超限"
        elif "parsing" in etype:
            text = f"{label}格式有误"
        else:
            text = f"{label}填写有误"
        if text not in parts:
            parts.append(text)
    return "；".join(parts) if parts else "参数校验失败"


def register_exception_handlers(app: FastAPI) -> None:
    @app.exception_handler(AppException)
    async def _app_exc(_: Request, exc: AppException):
        return JSONResponse(
            status_code=exc.code,
            content={"code": exc.code, "message": exc.message, "data": None},
        )

    @app.exception_handler(RequestValidationError)
    async def _validation_exc(_: Request, exc: RequestValidationError):
        # A missing-field error may include the entire request body in input.
        errors = [{key: value for key, value in error.items() if key != "input"}
                  for error in exc.errors()]
        return JSONResponse(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            content={
                "code": 422,
                "message": _friendly_validation_message(errors),
                "data": errors,
            },
        )

    # 兜底：没被上面接住的异常（真正的 Bug）。不注册时 Starlette 回纯文本，前端拿不到 JSON/code。
    # 响应只透异常类名、不带 str(exc)：异常消息常混 SQL/连接串/密钥，回给浏览器等于泄露内部状态。
    @app.exception_handler(Exception)
    async def _unhandled_exc(request: Request, exc: Exception):
        # 堆栈不在这里打：uvicorn 会把重抛的异常打一整条 traceback 到 stderr，这里再打就是两遍。
        # 只留一行结构化摘要（event=http.unhandled）把堆栈和"哪个请求炸的"对上。
        # detail 带 str(exc) 是刻意的：异常消息只在日志给运维看，不回给浏览器。
        log_event(
            logger,
            logging.ERROR,
            "http.unhandled",
            method=request.method,
            path=request.url.path,
            error=type(exc).__name__,
            detail=str(exc),
        )
        # 把 request id 补回响应头：500 由最外层发出，RequestContextMiddleware 的 send 包装加不上头。
        # id 由中间件写进 scope["state"]，这里读得到（contextvar 读不到）。
        request_id = getattr(request.state, "request_id", "")
        return JSONResponse(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            content={
                "code": 500,
                "message": (
                    f"服务器内部错误（{type(exc).__name__}）："
                    "这次请求在后端抛了未处理的异常，完整堆栈见 logs/backend.error.log"
                ),
                "data": None,
            },
            headers={REQUEST_ID_HEADER: request_id} if request_id else None,
        )
