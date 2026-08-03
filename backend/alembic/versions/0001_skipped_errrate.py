"""add skipped stat to execution_records and float error_rate to perf_results

Revision ID: 0001_skipped_errrate
Revises:
Create Date: 2026-08-02
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "0001_skipped_errrate"
down_revision: Union[str, None] = None
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    # 1) 执行记录新增 skipped 字段（UI 用例未装 Playwright 时不伪装通过，单独统计）
    with op.batch_alter_table("execution_records", schema=None) as batch_op:
        batch_op.add_column(sa.Column("skipped", sa.Integer(), nullable=False, server_default="0"))

    # 2) 压测 error_rate 由 Integer(误存千分比语义) 改 Float(百分比 0~100，与 metrics 口径一致)
    with op.batch_alter_table("perf_results", schema=None) as batch_op:
        batch_op.alter_column(
            "error_rate",
            existing_type=sa.Integer(),
            type_=sa.Float(),
            existing_nullable=True,
            existing_server_default="0",
        )


def downgrade() -> None:
    with op.batch_alter_table("perf_results", schema=None) as batch_op:
        batch_op.alter_column(
            "error_rate",
            existing_type=sa.Float(),
            type_=sa.Integer(),
            existing_nullable=True,
            existing_server_default="0",
        )
    with op.batch_alter_table("execution_records", schema=None) as batch_op:
        batch_op.drop_column("skipped")
