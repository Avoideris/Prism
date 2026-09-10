"""perf engineering closure: scheduled/CI perf targets + SLA thresholds

Revision ID: 0026_perf_sla_schedule_ci
Revises: 0025_perf_group_rps_dataset
Create Date: 2026-09-08

三件事一次补齐（都只加可空列，老行语义不变）：
  - schedule_tasks.perf_group_id：定时压测目标（target_type 新增 "perf"）。
    刻意不建外键：线程组可被单独删除，定时任务不该跟着消失（与 last_record_id 同心智）；
  - ci_triggers：target_type 从 (suite, case) 扩到 (suite, case, perf)，perf 时
    target_id 存 perf_thread_groups.id（列本身不用改）；env_id 让 CI 触发的压测
    也能选执行环境（case/suite 的环境走请求体，压测没有"请求体环境"这一层）；
  - perf_thread_groups 的 SLA 三列（sla_tps 下限 / sla_p95_ms 上限 / sla_error_rate 上限），
    全空 = 不设门槛；任一越线 → 该次压测终态判 failed 并写明越线项，通知随终态走。

开发库由 lifespan 的 create_all + _heal_missing_columns 直接长出同几列，本迁移是生产口径。
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

revision: str = "0026_perf_sla_schedule_ci"
down_revision: Union[str, None] = "0025_perf_group_rps_dataset"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    from app.migration_guard import add_missing_columns

    add_missing_columns(
        "schedule_tasks",
        sa.Column("perf_group_id", sa.Integer(), nullable=True),
    )
    add_missing_columns(
        "ci_triggers",
        sa.Column("env_id", sa.Integer(), nullable=True),
    )
    add_missing_columns(
        "perf_thread_groups",
        sa.Column("sla_tps", sa.Integer(), nullable=True),
        sa.Column("sla_p95_ms", sa.Integer(), nullable=True),
        sa.Column("sla_error_rate", sa.Float(), nullable=True),
    )


def downgrade() -> None:
    with op.batch_alter_table("schedule_tasks", schema=None) as batch_op:
        batch_op.drop_column("perf_group_id")
    with op.batch_alter_table("ci_triggers", schema=None) as batch_op:
        batch_op.drop_column("env_id")
    with op.batch_alter_table("perf_thread_groups", schema=None) as batch_op:
        batch_op.drop_column("sla_error_rate")
        batch_op.drop_column("sla_p95_ms")
        batch_op.drop_column("sla_tps")
