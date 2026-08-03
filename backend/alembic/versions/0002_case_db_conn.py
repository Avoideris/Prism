"""add db_conn_id to test_cases for database assertions

Revision ID: 0002_case_db_conn
Revises: 0001_skipped_errrate
Create Date: 2026-08-02
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "0002_case_db_conn"
down_revision: Union[str, None] = "0001_skipped_errrate"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    # 用例级绑定被测数据库连接：供 db 类型断言跑 SQL 比对用。可空（不绑则不能配 db 断言）。
    with op.batch_alter_table("test_cases", schema=None) as batch_op:
        batch_op.add_column(sa.Column("db_conn_id", sa.Integer(), nullable=True))
        batch_op.create_index("ix_test_cases_db_conn_id", ["db_conn_id"], unique=False)


def downgrade() -> None:
    with op.batch_alter_table("test_cases", schema=None) as batch_op:
        batch_op.drop_index("ix_test_cases_db_conn_id")
        batch_op.drop_column("db_conn_id")
