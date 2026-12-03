"""add metrics_url to perf_plans for server CPU collection

Revision ID: 0003_perf_metrics_url
Revises: 0002_case_db_conn
Create Date: 2026-08-04
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

from app.migration_guard import add_missing_columns


revision: str = "0003_perf_metrics_url"
down_revision: Union[str, None] = "0002_case_db_conn"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    # 性能计划新增「被测端 CPU 指标采集端点」，用于真实采集服务器 CPU（基线 §3.15）。
    # 留空则停用 CPU 采集，结果中 cpu_used 保持 None 并如实标注「未配置采集端点」。
    add_missing_columns("perf_plans", sa.Column("metrics_url", sa.String(length=512), nullable=True))


def downgrade() -> None:
    with op.batch_alter_table("perf_plans", schema=None) as batch_op:
        batch_op.drop_column("metrics_url")
