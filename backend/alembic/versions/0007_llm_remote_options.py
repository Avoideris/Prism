"""add remote discovery options to llm configs

Revision ID: 0007_llm_remote_options
Revises: 0006_api_precondition
Create Date: 2026-08-15
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "0007_llm_remote_options"
down_revision: Union[str, None] = "0006_api_precondition"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    with op.batch_alter_table("llm_configs", schema=None) as batch_op:
        batch_op.add_column(sa.Column("user_agent", sa.String(length=512), nullable=True))
        batch_op.add_column(
            sa.Column(
                "usage_query_enabled",
                sa.Integer(),
                nullable=False,
                server_default="0",
            )
        )


def downgrade() -> None:
    with op.batch_alter_table("llm_configs", schema=None) as batch_op:
        batch_op.drop_column("usage_query_enabled")
        batch_op.drop_column("user_agent")
