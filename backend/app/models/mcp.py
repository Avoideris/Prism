"""MCP server configuration and tool-call audit models."""
from datetime import datetime

from sqlalchemy import ForeignKey, Integer, String, Text
from sqlalchemy.orm import Mapped, mapped_column

from app.database import Base
from app.models.mixins import IDMixin, TimestampMixin, UTCDateTime


class McpServer(IDMixin, TimestampMixin, Base):
    __tablename__ = "mcp_servers"

    name: Mapped[str] = mapped_column(String(128))
    transport: Mapped[str] = mapped_column(String(32), default="streamable_http")
    url: Mapped[str] = mapped_column(String(1024))
    headers_encrypted: Mapped[str] = mapped_column(Text, default="")
    enabled: Mapped[int] = mapped_column(Integer, default=1, server_default="1")
    allow_private: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    verify_tls: Mapped[int] = mapped_column(Integer, default=1, server_default="1")
    timeout_seconds: Mapped[int] = mapped_column(Integer, default=30, server_default="30")
    # Keep the Python default, but do not emit a MySQL-incompatible TEXT default.
    allowed_tools: Mapped[str] = mapped_column(Text, default="[]")
    last_tools: Mapped[str | None] = mapped_column(Text, nullable=True)
    last_error: Mapped[str | None] = mapped_column(Text, nullable=True)
    last_checked_at: Mapped[datetime | None] = mapped_column(UTCDateTime, nullable=True)
    created_by: Mapped[int | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL"), nullable=True, index=True
    )


class McpToolCall(IDMixin, TimestampMixin, Base):
    __tablename__ = "mcp_tool_calls"

    session_id: Mapped[int | None] = mapped_column(
        ForeignKey("chat_sessions.id", ondelete="SET NULL"), nullable=True, index=True
    )
    user_id: Mapped[int | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL"), nullable=True, index=True
    )
    server_id: Mapped[int | None] = mapped_column(
        ForeignKey("mcp_servers.id", ondelete="SET NULL"), nullable=True, index=True
    )
    call_id: Mapped[str | None] = mapped_column(String(128), nullable=True)
    tool_name: Mapped[str] = mapped_column(String(255))
    status: Mapped[str] = mapped_column(String(32), default="running")
    arguments_json: Mapped[str | None] = mapped_column(Text, nullable=True)
    result_preview: Mapped[str | None] = mapped_column(Text, nullable=True)
    error: Mapped[str | None] = mapped_column(Text, nullable=True)
    duration_ms: Mapped[int | None] = mapped_column(Integer, nullable=True)
