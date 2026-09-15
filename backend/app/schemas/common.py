"""跨模块共用的响应形状。

目前只有分页信封一个 —— 但它必须是**唯一一份**：§1.12d 要把全仓列表端点统一到
分页上，如果每个路由自己拼 `{"items":..., "total":...}`，字段名迟早会分岔
（`total` / `count` / `total_count`），前端就得为每个接口写一套适配。
"""
from typing import Generic, TypeVar

from pydantic import BaseModel

T = TypeVar("T")

__all__ = ["PageOut"]


class PageOut(BaseModel, Generic[T]):
    """分页信封。字段语义与 `core/pagination.page_payload` 一一对应。

    `pages` 是派生值（`ceil(total / page_size)`），由后端算好给前端 ——
    让前端自己算就有两种取整口径，两边必然分岔。
    """

    items: list[T]
    total: int
    page: int
    page_size: int
    pages: int
