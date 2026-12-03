"""add post-condition teardown + api_steps to test_cases

Revision ID: 0005_case_postcond
Revises: 0004_artifact_session_setnull
Create Date: 2026-08-05

为用例增加「后置处理（Teardown）」能力（需求 §3.11，2026-08-05）：
- post_language / post_script / post_dependencies：与前置条件对称的脚本通道。
- post_db_conn_id：绑定后置清理目标库（执行清理 SQL；断/清理分离）。
- api_steps：接口步骤多选数组（单步可批量引用多条接口，需求 §3.11 步骤多选）。
后置处理在用例执行结束（通过/失败均触发）后运行，核心场景=清理数据库脏数据。
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

from app.migration_guard import add_missing_columns, create_index_if_missing


revision: str = "0005_case_postcond"
down_revision: Union[str, None] = "0004_artifact_session_setnull"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    add_missing_columns(
        "test_cases",
        # 接口步骤多选（JSON 数组字符串）：每元素 {api_ids:[int], title?:str}
        sa.Column("api_steps", sa.Text(), nullable=True),
        # 后置处理（Teardown）
        sa.Column("post_language", sa.String(length=16), nullable=True),
        sa.Column("post_script", sa.Text(), nullable=True),
        sa.Column("post_dependencies", sa.Text(), nullable=True),
        sa.Column("post_db_conn_id", sa.Integer(), nullable=True),
    )
    create_index_if_missing("ix_test_cases_post_db_conn_id", "test_cases", ["post_db_conn_id"])

    # post_language 对存量行补默认（与模型 default=python 对齐），避免 NOT NULL 语义残留。
    # 不加判据：重跑一次得到的还是同一个值（同 0014 的回填）。
    op.execute("UPDATE test_cases SET post_language = 'python' WHERE post_language IS NULL")


def downgrade() -> None:
    with op.batch_alter_table("test_cases", schema=None) as batch_op:
        batch_op.drop_index("ix_test_cases_post_db_conn_id")
        batch_op.drop_column("post_db_conn_id")
        batch_op.drop_column("post_dependencies")
        batch_op.drop_column("post_script")
        batch_op.drop_column("post_language")
        batch_op.drop_column("api_steps")
