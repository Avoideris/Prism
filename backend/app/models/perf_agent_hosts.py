"""SSH 托管的施压机配置。

这张表描述「Prism 如何连到一台机器并部署 agent」，不是 agent 在线名册。
真实的在线/忙碌/心跳仍以 ``perf_agents`` 为准，两者通过唯一的 ``name``
关联。这样 SSH 连接失败不会伪造一台「已注册」的 agent。
"""
from datetime import datetime

from sqlalchemy import Integer, String, Text
from sqlalchemy.orm import Mapped, mapped_column

from app.database import Base
from app.models.mixins import IDMixin, TimestampMixin, UTCDateTime


class PerfAgentHost(IDMixin, TimestampMixin, Base):
    """Prism 托管的一台 SSH 施压机。"""

    __tablename__ = "perf_agent_hosts"

    name: Mapped[str] = mapped_column(String(128), unique=True, index=True)
    host: Mapped[str] = mapped_column(String(255), index=True)
    port: Mapped[int] = mapped_column(Integer, default=22)
    username: Mapped[str] = mapped_column(String(128))
    # Fernet 密文，读 API 永不返回。
    password_encrypted: Mapped[str] = mapped_column(Text)

    ssh_status: Mapped[str] = mapped_column(String(16), default="unknown", index=True)
    deploy_status: Mapped[str] = mapped_column(String(24), default="pending", index=True)
    ssh_latency_ms: Mapped[int | None] = mapped_column(Integer, nullable=True)
    last_ssh_check_at: Mapped[datetime | None] = mapped_column(
        UTCDateTime, nullable=True, index=True
    )
    last_deployed_at: Mapped[datetime | None] = mapped_column(
        UTCDateTime, nullable=True
    )
    last_error: Mapped[str | None] = mapped_column(Text, nullable=True)
    host_key_fingerprint: Mapped[str | None] = mapped_column(String(160), nullable=True)
    created_by: Mapped[int | None] = mapped_column(Integer, nullable=True, index=True)
