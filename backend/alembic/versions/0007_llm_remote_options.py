"""add remote discovery options to llm configs

Revision ID: 0007_llm_remote_options
Revises: 0006_api_precondition
Create Date: 2026-08-15
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

from app.migration_guard import needs_column


revision: str = "0007_llm_remote_options"
down_revision: Union[str, None] = "0006_api_precondition"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    # 这条**只能逐列判**，不能"两列都在才跳"：`usage_query_enabled` 是全链里唯一一个
    # 模型已经撤了声明、库里却留着的列（见 `app/models/ai.py` 那条注释——SQLite 删列要
    # 整表重建，不值当）。于是 `0000_initial` 按当前 metadata 建出来的库里
    # **`user_agent` 在、`usage_query_enabled` 不在**，一起判就会整条落空、
    # 然后炸在 "duplicate column name: user_agent" 上。
    add_user_agent = needs_column("llm_configs", "user_agent")
    add_usage_query = needs_column("llm_configs", "usage_query_enabled")
    if not (add_user_agent or add_usage_query):
        return

    with op.batch_alter_table("llm_configs", schema=None) as batch_op:
        if add_user_agent:
            batch_op.add_column(sa.Column("user_agent", sa.String(length=512), nullable=True))
        if add_usage_query:
            batch_op.add_column(
                sa.Column(
                    "usage_query_enabled",
                    sa.Integer(),
                    nullable=False,
                    server_default="0",
                )
            )


def downgrade() -> None:
    with op.batch_alter_table("llm_configs", schema=None) as batch_op:
        batch_op.drop_column("usage_query_enabled")
        batch_op.drop_column("user_agent")
