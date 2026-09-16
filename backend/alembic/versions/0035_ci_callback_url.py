"""ci_triggers: callback_url 列（执行完成后的状态回调地址）

Revision ID: 0035_ci_callback_url
Revises: 0034_encrypt_llm_keys
Create Date: 2026-09-13

`POST /ci/trigger` 是同步的，调用方本来就能从响应里拿到 status。但压测那种跑几分钟的
目标会让 CI 挂一个长连接直到超时，所以补一条出站回调：执行完成后平台主动 POST 终态
JSON 回触发器上配的地址（形状见 `services/ci_callback.build_payload`）。

**无存量回填**：NULL = 不回调，正是既有行为，补出来的列天然正确。
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "0035_ci_callback_url"
down_revision: Union[str, None] = "0034_encrypt_llm_keys"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    from app.migration_guard import add_missing_columns

    add_missing_columns(
        "ci_triggers",
        sa.Column("callback_url", sa.String(length=512), nullable=True),
    )


def downgrade() -> None:
    with op.batch_alter_table("ci_triggers", schema=None) as batch_op:
        batch_op.drop_column("callback_url")
