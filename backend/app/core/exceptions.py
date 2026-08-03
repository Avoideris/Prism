"""自定义异常与统一异常处理。"""
from fastapi import FastAPI, Request, status
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse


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
