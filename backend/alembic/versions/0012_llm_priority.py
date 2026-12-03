"""llm failover priority

故障转移顺序此前硬编码 is_default desc, id asc，用户无法干预。
priority 越小越先试，默认 100 使既有数据的相对顺序不变（同值时退回旧规则）。
"""
from alembic import op
import sqlalchemy as sa

from app.migration_guard import add_missing_columns

revision = "0012_llm_priority"
down_revision = "0011_recorded_scripts_skill_reason"
branch_labels = None
depends_on = None


def upgrade() -> None:
    add_missing_columns(
        "llm_configs",
        sa.Column("priority", sa.Integer(), nullable=False, server_default="100"),
        batch=False,
    )


def downgrade() -> None:
    op.drop_column("llm_configs", "priority")
