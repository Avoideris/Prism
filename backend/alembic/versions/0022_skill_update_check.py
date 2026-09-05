"""track skill commit sha for update checks"""
from alembic import op
import sqlalchemy as sa

from app.migration_guard import needs_column

revision = "0022_skill_update_check"
down_revision = "0021_schedule_tasks"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # 逐列判：三列一起判会出现"补了一列另两列被整条跳过"。
    # 时间列用 DateTime 而非 UTCDateTime —— 迁移里只需要建列，时区口径归模型层
    # （UTCDateTime 是 TypeDecorator，落到 DDL 上仍是 DATETIME）。
    if needs_column("skills", "commit_sha"):
        op.add_column("skills", sa.Column("commit_sha", sa.String(40), nullable=True))
    if needs_column("skills", "remote_sha"):
        op.add_column("skills", sa.Column("remote_sha", sa.String(40), nullable=True))
    if needs_column("skills", "last_checked_at"):
        op.add_column("skills", sa.Column("last_checked_at", sa.DateTime(), nullable=True))


def downgrade() -> None:
    op.drop_column("skills", "last_checked_at")
    op.drop_column("skills", "remote_sha")
    op.drop_column("skills", "commit_sha")
