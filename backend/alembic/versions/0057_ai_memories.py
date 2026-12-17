"""Add user_memories table for cross-session AI memory.

Revision ID: 0057_ai_memories
Revises: 0056_ai_projects_flows
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

revision: str = "0057_ai_memories"
down_revision: Union[str, None] = "0056_ai_projects_flows"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    if not inspector.has_table("user_memories"):
        op.create_table(
            "user_memories",
            sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
            sa.Column(
                "user_id",
                sa.Integer(),
                sa.ForeignKey("users.id", ondelete="CASCADE"),
                nullable=False,
            ),
            sa.Column("content", sa.Text(), nullable=False),
            sa.Column("is_manual", sa.Integer(), nullable=False, server_default="0"),
            sa.Column("created_at", sa.DateTime(), nullable=False, server_default=sa.func.now()),
            sa.Column("updated_at", sa.DateTime(), nullable=False, server_default=sa.func.now()),
        )
        op.create_index("ix_user_memories_id", "user_memories", ["id"])
        op.create_index("ix_user_memories_user_id", "user_memories", ["user_id"])


def downgrade() -> None:
    raise RuntimeError(
        "Forward-only migration chain; restore a database backup for rollback"
    )
