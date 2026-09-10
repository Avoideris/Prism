"""perf run lifecycle columns (status / group_id / error)

Revision ID: 0024_perf_run_status
Revises: 0023_recording_sessions
Create Date: 2026-09-08

背景：/perf/run 从同步阻塞改成后台执行（可中途停止、SSE 实时订阅逐秒进度），结果行
必须能表达「在跑 / 跑完 / 失败 / 被停止」的生命周期，而不是只在跑完那一刻才落库：
  - status：结果行现在在开跑前就插入（前端拿 result_id 去挂 SSE 流），跑完由后台
    任务回写终态。历史行补 "done"——它们本来就只在跑完时才存在，语义正好吻合；
  - group_id：记录是哪个线程组压出来的（此前只有 plan_id，同计划多个线程组的历史
    分不清是谁的）。刻意不建外键：线程组可被单独删除，历史不该跟着被级联清掉；
  - error：失败原因。failed 行往往没有 metrics 可读，原因必须单独有落点。

开发库由 main.py lifespan 的 create_all + _heal_missing_columns 直接长出同几列，
本迁移是生产口径。
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

revision: str = "0024_perf_run_status"
down_revision: Union[str, None] = "0023_recording_sessions"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    from app.migration_guard import add_missing_columns

    add_missing_columns(
        "perf_results",
        sa.Column("group_id", sa.Integer(), nullable=True),
        sa.Column("status", sa.String(length=16), nullable=False, server_default="done"),
        sa.Column("error", sa.Text(), nullable=True),
    )


def downgrade() -> None:
    bind = op.get_bind()
    if bind.dialect.name != "mysql":
        # 仅 SQLite 需要这步：batch_alter_table 重建表时会把现存索引原样重建，而索引
        # 还指着正要删的列——不先删就是 "no such column: status"
        # （test_migration_chain 的 head→base→head 往返抓到过）。
        # MySQL 上删列会自动带走只引用它的索引，且 DROP INDEX 没有 IF EXISTS 语法。
        op.execute("DROP INDEX IF EXISTS ix_perf_results_status")
    with op.batch_alter_table("perf_results", schema=None) as batch_op:
        batch_op.drop_column("error")
        batch_op.drop_column("status")
        batch_op.drop_column("group_id")
