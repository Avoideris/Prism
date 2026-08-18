"""persist chat generation status

Revision ID: 0008_chat_generation_status
Revises: 0007_llm_remote_options
Create Date: 2026-08-15
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "0008_chat_generation_status"
down_revision: Union[str, None] = "0007_llm_remote_options"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    with op.batch_alter_table("chat_sessions", schema=None) as batch_op:
        batch_op.add_column(
            sa.Column("generation_status", sa.String(length=16), nullable=False, server_default="idle")
        )
        batch_op.add_column(sa.Column("generation_error", sa.Text(), nullable=True))
        batch_op.add_column(sa.Column("generation_started_at", sa.DateTime(timezone=True), nullable=True))


def downgrade() -> None:
    with op.batch_alter_table("chat_sessions", schema=None) as batch_op:
        batch_op.drop_column("generation_started_at")
        batch_op.drop_column("generation_error")
        batch_op.drop_column("generation_status")
