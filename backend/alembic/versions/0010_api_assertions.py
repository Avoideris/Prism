"""add default assertions to api assets

Revision ID: 0010_api_assertions
Revises: 0009_skill_artifact_duration
"""
from alembic import op
import sqlalchemy as sa

from app.migration_guard import add_missing_columns

revision = "0010_api_assertions"
down_revision = "0009_skill_artifact_duration"
branch_labels = None
depends_on = None


def upgrade() -> None:
    add_missing_columns("apis", sa.Column("assertions", sa.Text(), nullable=True), batch=False)


def downgrade() -> None:
    op.drop_column("apis", "assertions")
