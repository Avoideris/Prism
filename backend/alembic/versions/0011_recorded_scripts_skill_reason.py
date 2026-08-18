"""persist recorded pytest scripts and skill import failure reason"""
from alembic import op
import sqlalchemy as sa

revision = "0011_recorded_scripts_skill_reason"
down_revision = "0010_api_assertions"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("test_cases", sa.Column("script_source", sa.Text(), nullable=True))
    op.add_column("skills", sa.Column("status_reason", sa.Text(), nullable=True))


def downgrade() -> None:
    op.drop_column("skills", "status_reason")
    op.drop_column("test_cases", "script_source")

