"""llm_configs: 计价单价（price_input / price_output）

用量统计要出「费用趋势」，需要知道每个模型每 token 多少钱。给 llm_configs 加两列
计价单价（每 100 万 token 的金额，货币无关纯数字，分输入/输出两档，与多数厂商口径一致）。

NULL = 没配价：用量统计里该模型费用算 0 并标「未配价」。老数据默认 NULL，不影响
既有 token 统计。
"""
from typing import Sequence, Union

import sqlalchemy as sa

revision: str = "0041_llm_config_price"
down_revision: Union[str, None] = "0040_element_api_capture"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    from app.migration_guard import add_missing_columns

    add_missing_columns(
        "llm_configs",
        sa.Column("price_input", sa.Float(), nullable=True),
        sa.Column("price_output", sa.Float(), nullable=True),
    )


def downgrade() -> None:
    from alembic import op

    with op.batch_alter_table("llm_configs", schema=None) as batch_op:
        for name in ("price_input", "price_output"):
            batch_op.drop_column(name)
