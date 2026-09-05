"""persist recorded pytest scripts and skill import failure reason"""
from alembic import op
import sqlalchemy as sa

from app.migration_guard import needs_column

revision = "0011_recorded_scripts_skill_reason"
down_revision = "0010_api_assertions"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # 这条动两张表，判据也就分两句：整条一起判会出现"一张表补了另一张没补"时整条被跳过。
    if needs_column("test_cases", "script_source"):
        op.add_column("test_cases", sa.Column("script_source", sa.Text(), nullable=True))
    if needs_column("skills", "status_reason"):
        op.add_column("skills", sa.Column("status_reason", sa.Text(), nullable=True))


def downgrade() -> None:
    op.drop_column("skills", "status_reason")
    op.drop_column("test_cases", "script_source")

