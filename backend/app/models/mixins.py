"""通用混入类，为模型提供 ID、时间戳等字段。"""
from datetime import datetime, timezone

from sqlalchemy import DateTime, TypeDecorator, func
from sqlalchemy.orm import Mapped, mapped_column


def utcnow() -> datetime:
    """当前时刻（**带 UTC 时区**）。所有时间戳的唯一来源。

    刻意不用 ``func.now()`` 交给数据库生成：SQLite 的 ``CURRENT_TIMESTAMP`` 返回 UTC，
    而 MySQL 的 ``NOW()`` 返回**会话时区**的本地时间——同一份代码在开发库与生产库
    会写进相差 8 小时的值，且两边都"看着像对的"。时间戳在 Python 侧生成，两种库一致。
    """
    return datetime.now(timezone.utc)


class UTCDateTime(TypeDecorator):
    """时区语义明确的 DateTime：进库统一存 UTC，出库统一带 ``tzinfo=utc``。

    为什么必须自己包一层：SQLite / MySQL 的 DATETIME **都不存时区**，SQLAlchemy 写入时
    直接把 tzinfo 丢掉，读出来是 naive datetime。naive 一路 ``isoformat()`` 到前端就成了
    ``"2026-08-19T02:26:37"``（没有偏移量），而 JS 的 ``new Date()`` 按 ECMA-262 规范
    把**不带偏移量**的日期时间串当**本地时间**解析——中国区就整整差 8 小时，
    「生成时间」显示成 8 小时前。所以偏移量必须在出库时补回去。

    DDL 不变（两种库的 DATETIME 列本来就没有时区信息），因此**无需迁移**；
    库里已有的 naive 值本就是 UTC（SQLite 的 ``CURRENT_TIMESTAMP``），补 UTC 即正确。
    """

    impl = DateTime
    cache_ok = True

    def process_bind_param(self, value: datetime | None, dialect) -> datetime | None:
        if value is None:
            return None
        if value.tzinfo is None:
            return value  # naive 一律按 UTC 解释（本仓所有写入点都产 UTC）
        return value.astimezone(timezone.utc).replace(tzinfo=None)

    def process_result_value(self, value: datetime | None, dialect) -> datetime | None:
        if value is None:
            return None
        if value.tzinfo is None:
            return value.replace(tzinfo=timezone.utc)
        return value.astimezone(timezone.utc)


class IDMixin:
    """主键 ID 混入。"""
    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True, index=True)


class TimestampMixin:
    """时间戳混入：created_at / updated_at（均为 UTC，出库带时区）。

    ``server_default`` 保留只为兜住绕过 ORM 的裸 SQL 插入（迁移脚本等）；
    走 ORM 的路径一律用 Python 侧的 ``default`` / ``onupdate``，见 :func:`utcnow`。
    """
    created_at: Mapped[datetime] = mapped_column(
        UTCDateTime, default=utcnow, server_default=func.now(), nullable=False
    )
    updated_at: Mapped[datetime] = mapped_column(
        UTCDateTime,
        default=utcnow,
        onupdate=utcnow,
        server_default=func.now(),
        nullable=False,
    )
