"""param datasets: structured parametrized data bound to cases

Revision ID: 0013_param_dataset
Revises: 0012_llm_priority
Create Date: 2026-08-18

参数化数据从「scope=param 的变量 JSON 文本框」升级为独立的列+行数据集（§3.7）：
一行数据 = 一个 pytest 测试项。用例通过 param_dataset_id 显式绑定，
param_row_ids 勾选要跑哪几行（存行 id，中间插行不会让勾选错位）。
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

from app.migration_guard import add_missing_columns, create_index_if_missing, has_table


revision: str = "0013_param_dataset"
down_revision: Union[str, None] = "0012_llm_priority"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    # 建新表 + 给老表加列，两件事各判一次；列与索引又各判一次
    # （老开发库上运行时补列把两个列补出来了、索引没建，一起判就会重复加列而炸）。
    if not has_table("param_datasets"):
        op.create_table(
            "param_datasets",
            sa.Column("id", sa.Integer(), primary_key=True),
            sa.Column("project_id", sa.Integer(), nullable=False),
            sa.Column("name", sa.String(length=128), nullable=False),
            sa.Column("description", sa.String(length=255), nullable=True),
            # manual(数据落在 rows) / sql(执行时现连被测库取数)
            sa.Column("source", sa.String(length=16), nullable=False, server_default="manual"),
            sa.Column("columns", sa.Text(), nullable=True),  # JSON: [{"name","description"}]
            sa.Column("rows", sa.Text(), nullable=True),     # JSON: [{"id","values","enabled","expect_fail","note"}]
            sa.Column("db_conn_id", sa.Integer(), nullable=True),
            sa.Column("sql", sa.Text(), nullable=True),
            sa.Column("max_rows", sa.Integer(), nullable=True),
            sa.Column("created_at", sa.DateTime(), nullable=True),
            sa.Column("updated_at", sa.DateTime(), nullable=True),
            sa.ForeignKeyConstraint(["project_id"], ["projects.id"], ondelete="CASCADE"),
            sa.ForeignKeyConstraint(["db_conn_id"], ["db_connections.id"]),
        )
        op.create_index("ix_param_datasets_project_id", "param_datasets", ["project_id"], unique=False)
        op.create_index("ix_param_datasets_name", "param_datasets", ["name"], unique=False)
        op.create_index("ix_param_datasets_db_conn_id", "param_datasets", ["db_conn_id"], unique=False)

    add_missing_columns(
        "test_cases",
        sa.Column("param_dataset_id", sa.Integer(), nullable=True),
        sa.Column("param_row_ids", sa.Text(), nullable=True),
    )
    create_index_if_missing("ix_test_cases_param_dataset_id", "test_cases", ["param_dataset_id"])


def downgrade() -> None:
    with op.batch_alter_table("test_cases", schema=None) as batch_op:
        batch_op.drop_index("ix_test_cases_param_dataset_id")
        batch_op.drop_column("param_row_ids")
        batch_op.drop_column("param_dataset_id")

    op.drop_index("ix_param_datasets_db_conn_id", table_name="param_datasets")
    op.drop_index("ix_param_datasets_name", table_name="param_datasets")
    op.drop_index("ix_param_datasets_project_id", table_name="param_datasets")
    op.drop_table("param_datasets")
