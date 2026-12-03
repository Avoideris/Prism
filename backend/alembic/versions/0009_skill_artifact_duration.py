"""add skill artifact generation duration

Revision ID: 0009_skill_artifact_duration
Revises: 0008_chat_generation_status
Create Date: 2026-08-15
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

from app.migration_guard import add_missing_columns


revision: str = "0009_skill_artifact_duration"
down_revision: Union[str, None] = "0008_chat_generation_status"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    add_missing_columns(
        "skill_artifacts", sa.Column("generation_duration_ms", sa.Integer(), nullable=True)
    )


def downgrade() -> None:
    with op.batch_alter_table("skill_artifacts", schema=None) as batch_op:
        batch_op.drop_column("generation_duration_ms")
