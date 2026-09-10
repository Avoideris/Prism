"""perf thread group: stepping stages (JMeter Custom Thread Groups 风格)

Revision ID: 0028_perf_group_stages
Revises: 0027_perf_ssh_collector
Create Date: 2026-09-08

阶梯加压场景：stages JSON 数组 [{users, ramp_sec, hold_sec}, ...]，累计并发语义
（阶段 i 在 ramp_sec 秒内从上一阶段的值爬到 users，再持住 hold_sec 秒）。
非空时优先生效，users/spawn_rate/duration_sec 退化为遗留字段——既有线程组不迁移
（stages 为 NULL 即简单模式），行为零变化。
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

revision: str = "0028_perf_group_stages"
down_revision: Union[str, None] = "0027_perf_ssh_collector"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    from app.migration_guard import add_missing_columns

    add_missing_columns(
        "perf_thread_groups",
        sa.Column("stages", sa.Text(), nullable=True),
    )


def downgrade() -> None:
    with op.batch_alter_table("perf_thread_groups", schema=None) as batch_op:
        batch_op.drop_column("stages")
