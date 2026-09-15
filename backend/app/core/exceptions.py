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


def register_exception_handlers(app: FastAPI) -> None:
    @app.exception_handler(AppException)
    async def _app_exc(_: Request, exc: AppException):
        return JSONResponse(
            status_code=exc.code,
            content={"code": exc.code, "message": exc.message, "data": None},
        )

    @app.exception_handler(RequestValidationError)
    async def _validation_exc(_: Request, exc: RequestValidationError):
        return JSONResponse(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            content={"code": 422, "message": "参数校验失败", "data": exc.errors()},
        )

    # 兜底：没被上面两个接住的异常（真正的 Bug）。不注册这一条时 Starlette 回的是
    # `Internal Server Error` 纯文本 —— 前端拿到的既不是 JSON 也没有 code，只能靠
    # 猜（api.ts 里那段"后端是不是没起"的探测就是为这个写的）。这里补成同一个信封，
    # 让"后端炸了"和"后端没起"在界面上是两句不同的话。
    #
    # 只透出异常**类名**，不带 str(exc)：异常消息里常年混着 SQL 片段、连接串、
    # 密钥参数（`dbconn`/`llm` 那几条路尤其），回给浏览器等于开一个读内部状态的口子。
    # 类名足够让人判断"是我请求写错了还是后端有 Bug"，其余去日志里看。
    @app.exception_handler(Exception)
    async def _unhandled_exc(request: Request, exc: Exception):
        # 堆栈不在这里打：Starlette 的 ServerErrorMiddleware 调完本处理器还会把异常
        # 重新抛出去，uvicorn 接住后自己会打一整条 traceback 到 stderr（= logs/
        # backend.error.log，见 scripts/project.ps1 的 -RedirectStandardError）。
        # 这里再来一次 exception() 就是同一个堆栈打两遍。留一行带路径的摘要，
        # 用来把日志里的堆栈和"哪个请求炸的"对上。
        # 结构化事件（§1.12a）：事件名稳定、字段机器可读，可以直接写告警规则
        # （`event=http.unhandled`），不必靠正则去啃一句拼好的中文。
        # `detail` 里带 `str(exc)` 是**刻意**的：异常消息只在日志里给运维看，
        # 上面响应体那段注释说的是"不许回给浏览器"，不是"不许记下来"。
        # logfmt 渲染会对含空格/等号/换行的值加引号并转义，不会把一行拆散。
        log_event(
            logger,
            logging.ERROR,
            "http.unhandled",
            method=request.method,
            path=request.url.path,
            error=type(exc).__name__,
            detail=str(exc),
        )
        # 把 request id 补回响应头（§1.12a）：500 是本层发的 —— 它在中间件栈的
        # **最外层**（Starlette 固定如此），`RequestContextMiddleware` 那层的
        # send 包装看不到这次响应，加不上头。而 500 恰恰是最需要 id 去对日志的。
        # id 由中间件写进 `scope["state"]`，所以这里读得到（contextvar 读不到）。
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
