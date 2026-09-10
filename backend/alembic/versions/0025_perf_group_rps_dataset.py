"""perf thread group: rps / param_dataset_id (场景真实性五件套的落库面)

Revision ID: 0025_perf_group_rps_dataset
Revises: 0024_perf_run_status
Create Date: 2026-09-08

背景：压测从「并发数全速压」升级为可配场景：
  - rps：目标吞吐量（RPS 均摊到每个并发用户，locust constant_throughput 语义），
    None = 不限速全速压（旧行为）；
  - param_dataset_id：绑定参数化数据集，一个虚拟用户绑定一行（用户即账号），
    数据集行在开跑前由 API 层解析并序列化进引擎配置（子进程连不了库）。

param_dataset_id 刻意不建外键：数据集可被单独删除，压测配置不该被级联牵连
（与 PerfResult.group_id 同一心智）。开发库由 lifespan 的 create_all + 自愈补列。
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

revision: str = "0025_perf_group_rps_dataset"
down_revision: Union[str, None] = "0024_perf_run_status"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    from app.migration_guard import add_missing_columns

    add_missing_columns(
        "perf_thread_groups",
        sa.Column("rps", sa.Integer(), nullable=True),
        sa.Column("param_dataset_id", sa.Integer(), nullable=True),
    )


def downgrade() -> None:
    with op.batch_alter_table("perf_thread_groups", schema=None) as batch_op:
        batch_op.drop_column("param_dataset_id")
        batch_op.drop_column("rps")
