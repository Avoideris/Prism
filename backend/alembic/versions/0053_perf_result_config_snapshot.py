"""Persist export-safe performance run configuration."""

import sqlalchemy as sa

from app.migration_guard import add_missing_columns

revision = "0053_perf_result_config_snapshot"
down_revision = "0052_mcp_servers"
branch_labels = None
depends_on = None


def upgrade() -> None:
    add_missing_columns("perf_results", sa.Column("config_snapshot", sa.Text(), nullable=True))


def downgrade() -> None:
    raise RuntimeError("Forward-only migration chain; restore a database backup for rollback")
