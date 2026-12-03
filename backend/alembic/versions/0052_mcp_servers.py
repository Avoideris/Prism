"""Add remote MCP server configuration and tool-call audit tables.

Revision ID: 0052_mcp_servers
Revises: 0051_kb_document_ingest_error
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

revision: str = "0052_mcp_servers"
down_revision: Union[str, None] = "0051_kb_document_ingest_error"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def _extend_permissions() -> None:
    bind = op.get_bind()
    rows = bind.execute(sa.text("SELECT id, permissions FROM roles")).mappings().all()
    for row in rows:
        current = [
            item.strip()
            for item in (row["permissions"] or "").split(",")
            if item.strip()
        ]
        owned = set(current)
        changed = False
        if "llm:manage" in owned and "mcp:manage" not in owned:
            current.append("mcp:manage")
            changed = True
        if "ai:chat" in owned and "mcp:use" not in owned:
            current.append("mcp:use")
            changed = True
        if changed:
            bind.execute(
                sa.text("UPDATE roles SET permissions=:permissions WHERE id=:id"),
                {"permissions": ",".join(current), "id": row["id"]},
            )


def upgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    if not inspector.has_table("mcp_servers"):
        op.create_table(
            "mcp_servers",
        sa.Column("name", sa.String(128), nullable=False),
        sa.Column("transport", sa.String(32), nullable=False, server_default="streamable_http"),
        sa.Column("url", sa.String(1024), nullable=False),
        # MySQL rejects literal defaults on TEXT/BLOB columns. Application code
        # always supplies both serialized fields, so keep them NOT NULL without
        # a database default for cross-dialect compatibility.
        sa.Column("headers_encrypted", sa.Text(), nullable=False),
        sa.Column("enabled", sa.Integer(), nullable=False, server_default="1"),
        sa.Column("allow_private", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("verify_tls", sa.Integer(), nullable=False, server_default="1"),
        sa.Column("timeout_seconds", sa.Integer(), nullable=False, server_default="30"),
        sa.Column("allowed_tools", sa.Text(), nullable=False),
        sa.Column("last_tools", sa.Text(), nullable=True),
        sa.Column("last_error", sa.Text(), nullable=True),
        sa.Column("last_checked_at", sa.DateTime(), nullable=True),
        sa.Column(
            "created_by",
            sa.Integer(),
            sa.ForeignKey("users.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column("created_at", sa.DateTime(), nullable=False, server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime(), nullable=False, server_default=sa.func.now()),
        )
        op.create_index("ix_mcp_servers_id", "mcp_servers", ["id"])
        op.create_index("ix_mcp_servers_created_by", "mcp_servers", ["created_by"])
    inspector = sa.inspect(bind)
    if not inspector.has_table("mcp_tool_calls"):
        op.create_table(
            "mcp_tool_calls",
        sa.Column(
            "session_id",
            sa.Integer(),
            sa.ForeignKey("chat_sessions.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column(
            "user_id",
            sa.Integer(),
            sa.ForeignKey("users.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column(
            "server_id",
            sa.Integer(),
            sa.ForeignKey("mcp_servers.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column("call_id", sa.String(128), nullable=True),
        sa.Column("tool_name", sa.String(255), nullable=False),
        sa.Column("status", sa.String(32), nullable=False, server_default="running"),
        sa.Column("arguments_json", sa.Text(), nullable=True),
        sa.Column("result_preview", sa.Text(), nullable=True),
        sa.Column("error", sa.Text(), nullable=True),
        sa.Column("duration_ms", sa.Integer(), nullable=True),
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column("created_at", sa.DateTime(), nullable=False, server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime(), nullable=False, server_default=sa.func.now()),
        )
        op.create_index("ix_mcp_tool_calls_id", "mcp_tool_calls", ["id"])
        op.create_index("ix_mcp_tool_calls_session_id", "mcp_tool_calls", ["session_id"])
        op.create_index("ix_mcp_tool_calls_user_id", "mcp_tool_calls", ["user_id"])
        op.create_index("ix_mcp_tool_calls_server_id", "mcp_tool_calls", ["server_id"])
    _extend_permissions()


def downgrade() -> None:
    raise RuntimeError(
        "Forward-only migration chain; restore a database backup for rollback"
    )
