"""统一响应体与分页模型。"""
from typing import Generic, TypeVar

from pydantic import BaseModel

T = TypeVar("T")


class Resp(BaseModel, Generic[T]):
    """统一 API 响应。"""
    code: int = 200
    message: str = "success"
    data: T | None = None


class PageMeta(BaseModel):
    page: int
    page_size: int
    total: int


class PageResp(BaseModel, Generic[T]):
    code: int = 200
    message: str = "success"
    data: list[T] = []
    meta: PageMeta


def ok(data=None, message: str = "success"):
    return {"code": 200, "message": message, "data": data}
