"""项目配置模型：项目、环境、变量、数据库连接。"""
from sqlalchemy import ForeignKey, String, Text
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.database import Base
from app.models.mixins import IDMixin, TimestampMixin


class Project(IDMixin, TimestampMixin, Base):
    __tablename__ = "projects"

    name: Mapped[str] = mapped_column(String(128), index=True)
    description: Mapped[str | None] = mapped_column(Text, nullable=True)
    owner_id: Mapped[int | None] = mapped_column(ForeignKey("users.id"), nullable=True)

    environments: Mapped[list["Environment"]] = relationship(
        back_populates="project", cascade="all, delete-orphan", lazy="selectin"
    )


class Environment(IDMixin, TimestampMixin, Base):
    __tablename__ = "environments"

    project_id: Mapped[int] = mapped_column(
        ForeignKey("projects.id", ondelete="CASCADE"), index=True
    )
    name: Mapped[str] = mapped_column(String(64))
    base_url: Mapped[str] = mapped_column(String(512))
    # 环境级请求头/变量，JSON 字符串
    headers: Mapped[str | None] = mapped_column(Text, nullable=True)

    project: Mapped["Project"] = relationship(back_populates="environments")


class Variable(IDMixin, TimestampMixin, Base):
    """项目变量 / 参数化数据。"""
    __tablename__ = "variables"

    project_id: Mapped[int] = mapped_column(ForeignKey("projects.id", ondelete="CASCADE"), index=True)
    name: Mapped[str] = mapped_column(String(128), index=True)
    value: Mapped[str | None] = mapped_column(Text, nullable=True)
    scope: Mapped[str] = mapped_column(String(32), default="global")  # global(全局变量) / param(参数化数据集)
    description: Mapped[str | None] = mapped_column(String(255), nullable=True)


class DBConnection(IDMixin, TimestampMixin, Base):
    """目标数据库连接配置（支持多方言）。"""
    __tablename__ = "db_connections"

    project_id: Mapped[int | None] = mapped_column(ForeignKey("projects.id"), nullable=True, index=True)
    name: Mapped[str] = mapped_column(String(128))
    # 方言: mysql / kingbase(人大金仓) / dm(达梦) / postgres / sqlite / oracle / mssql / 其它
    dialect: Mapped[str] = mapped_column(String(32))
    host: Mapped[str] = mapped_column(String(255))
    port: Mapped[int] = mapped_column()
    username: Mapped[str] = mapped_column(String(128))
    # 生产应加密存储
    password: Mapped[str] = mapped_column(String(512))
    database: Mapped[str] = mapped_column(String(128))
