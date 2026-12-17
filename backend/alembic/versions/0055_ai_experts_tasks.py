"""Add AI experts and AI chat tasks tables.

Revision ID: 0055_ai_experts_tasks
Revises: 0054_prompt_presets
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

revision: str = "0055_ai_experts_tasks"
down_revision: Union[str, None] = "0054_prompt_presets"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    if not inspector.has_table("ai_experts"):
        op.create_table(
            "ai_experts",
            sa.Column("name", sa.String(128), nullable=False),
            sa.Column("description", sa.Text(), nullable=True),
            sa.Column("system_prompt", sa.Text(), nullable=False),
            sa.Column("skill_names", sa.Text(), nullable=True),
            sa.Column("kb_ids", sa.Text(), nullable=True),
            sa.Column(
                "llm_config_id",
                sa.Integer(),
                sa.ForeignKey("llm_configs.id"),
                nullable=True,
            ),
            sa.Column("is_default", sa.Integer(), nullable=False, server_default="0"),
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
        op.create_index("ix_ai_experts_id", "ai_experts", ["id"])
        op.create_index("ix_ai_experts_created_by", "ai_experts", ["created_by"])
    if not inspector.has_table("ai_chat_tasks"):
        op.create_table(
            "ai_chat_tasks",
            sa.Column(
                "session_id",
                sa.Integer(),
                sa.ForeignKey("chat_sessions.id"),
                nullable=True,
            ),
            sa.Column(
                "expert_id",
                sa.Integer(),
                sa.ForeignKey("ai_experts.id"),
                nullable=True,
            ),
            sa.Column("goal", sa.Text(), nullable=False),
            sa.Column("plan_json", sa.Text(), nullable=False),
            sa.Column("status", sa.String(16), nullable=False, server_default="planning"),
            sa.Column("current_step", sa.Integer(), nullable=False, server_default="0"),
            sa.Column("result", sa.Text(), nullable=True),
            sa.Column("error", sa.Text(), nullable=True),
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
        op.create_index("ix_ai_chat_tasks_id", "ai_chat_tasks", ["id"])
        op.create_index("ix_ai_chat_tasks_session_id", "ai_chat_tasks", ["session_id"])
        op.create_index("ix_ai_chat_tasks_created_by", "ai_chat_tasks", ["created_by"])


def downgrade() -> None:
    raise RuntimeError(
        "Forward-only migration chain; restore a database backup for rollback"
    )
