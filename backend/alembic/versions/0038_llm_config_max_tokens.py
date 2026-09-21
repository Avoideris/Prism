"""llm_configs: optional max_tokens (per-config generation cap)

Anthropic Messages 必填 max_tokens，本仓此前在调用体里写死 2048，长列表
（约 100 条用例）会被截在 ~30 条。本列可空：未配置时调用层仍发 2048，
OpenAI 兼容路径继续不传该字段（沿用网关默认）。没有存量回填。
"""
from typing import Sequence, Union

import sqlalchemy as sa

revision: str = "0038_llm_config_max_tokens"
down_revision: Union[str, None] = "0037_chat_message_usage"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    from app.migration_guard import add_missing_columns

    add_missing_columns(
        "llm_configs",
        sa.Column("max_tokens", sa.Integer(), nullable=True),
    )


def downgrade() -> None:
    from alembic import op

    with op.batch_alter_table("llm_configs", schema=None) as batch_op:
        batch_op.drop_column("max_tokens")
