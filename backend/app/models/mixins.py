"""通用混入类，为模型提供 ID、时间戳等字段。"""
from datetime import datetime

from sqlalchemy import DateTime, func
from sqlalchemy.orm import Mapped, mapped_column


class IDMixin:
    """主键 ID 混入。"""
    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True, index=True)


class TimestampMixin:
    """时间戳混入：created_at / updated_at。"""
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        onupdate=func.now(),
        nullable=False,
    )
