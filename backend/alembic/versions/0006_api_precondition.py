"""add api-level precondition columns to apis

Revision ID: 0006_api_precondition
Revises: 0005_case_postcond
Create Date: 2026-08-10

补齐「接口级前置条件」的迁移（需求 §3.9，模型 2026-08-07 已加列但迁移漏了）：
- pre_language / pre_script / pre_dependencies：接口资产自带的 setup 脚本通道。
与用例级 TestCase.pre_* 的区别：用例级整个用例只跑一次，接口级每次该接口被
步骤引用时都跑一次（见 app/models/testdesign.py 的 Api.pre_* 注释）。

开发库靠 main.py 的 _heal_missing_columns 运行时补列，因此这三列缺迁移一直
没暴露；MySQL 生产走 alembic upgrade head，缺了就会在读写接口时报 unknown
column。本迁移即为补齐该缺口。
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

from app.migration_guard import add_missing_columns


revision: str = "0006_api_precondition"
down_revision: Union[str, None] = "0005_case_postcond"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    add_missing_columns(
        "apis",
        sa.Column("pre_language", sa.String(length=16), nullable=True),
        sa.Column("pre_script", sa.Text(), nullable=True),
        # JSON 数组字符串，仅记录依赖不自动安装
        sa.Column("pre_dependencies", sa.Text(), nullable=True),
    )

    # pre_language 对存量行补默认（与模型 default=python 对齐），避免 NOT NULL 语义残留。
    # 不加判据：重跑一次得到的还是同一个值。
    op.execute("UPDATE apis SET pre_language = 'python' WHERE pre_language IS NULL")


def downgrade() -> None:
    with op.batch_alter_table("apis", schema=None) as batch_op:
        batch_op.drop_column("pre_dependencies")
        batch_op.drop_column("pre_script")
        batch_op.drop_column("pre_language")
