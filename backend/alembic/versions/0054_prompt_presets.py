"""Add AI chat prompt presets table.

Revision ID: 0054_prompt_presets
Revises: 0053_perf_result_config_snapshot
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

revision: str = "0054_prompt_presets"
down_revision: Union[str, None] = "0053_perf_result_config_snapshot"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    if not inspector.has_table("prompt_presets"):
        op.create_table(
            "prompt_presets",
            sa.Column("name", sa.String(128), nullable=False),
            sa.Column("content", sa.Text(), nullable=False),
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
        op.create_index("ix_prompt_presets_id", "prompt_presets", ["id"])
        op.create_index("ix_prompt_presets_created_by", "prompt_presets", ["created_by"])


def downgrade() -> None:
    raise RuntimeError(
        "Forward-only migration chain; restore a database backup for rollback"
    )
