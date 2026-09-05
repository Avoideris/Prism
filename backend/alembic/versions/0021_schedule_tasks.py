"""schedule tasks (定时任务)

Revision ID: 0021_schedule_tasks
Revises: 0020_exec_record_notes
Create Date: 2026-08-24

平台此前只有两条执行入口：手动（`/execution/run`）与 CI Webhook（`/ci/trigger`），
都得有人/有外部系统主动来敲。`ExecutionRecord.triggered_by` 的注释里一直写着
`manual / ci / schedule`，但 `schedule` 这个值从来没有任何代码写进去过——
本表就是把那第三条入口补齐。

三处刻意的建模选择（详见 `app/models/execution.py::ScheduleTask` 的注释）：
  - 两种调度语义（随机间隔 / 每日基准 + 随机抖动）共用一张表，靠 `mode` 分流；
  - `browsers` 存 JSON 数组而非三个布尔列——执行侧要的是「按勾选顺序依次跑」；
  - `last_record_id` 不建外键：执行记录可以被删，定时任务不该跟着消失。

时间列用 `sa.DateTime()`：`UTCDateTime` 是 TypeDecorator，DDL 落下来就是 DATETIME，
与 `0016_notifications` 那批列同形，因此这里照它的写法即可（迁移链门禁按列类型比对）。

开发库由 main.py lifespan 的 create_all 直接长出同一张表，本迁移是生产口径。
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

from app.migration_guard import has_table

revision: str = "0021_schedule_tasks"
down_revision: Union[str, None] = "0020_exec_record_notes"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    if has_table("schedule_tasks"):
        return  # 目标已就位：0000_initial 建的空库、或 create_all 长出来的老开发库

    op.create_table(
        "schedule_tasks",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("project_id", sa.Integer(), nullable=False),
        sa.Column("name", sa.String(length=128), nullable=False),
        sa.Column("mode", sa.String(length=16), nullable=False),
        sa.Column("min_minutes", sa.Integer(), nullable=False),
        sa.Column("max_minutes", sa.Integer(), nullable=False),
        sa.Column("daily_time", sa.String(length=5), nullable=False),
        sa.Column("jitter_max_minutes", sa.Integer(), nullable=False),
        sa.Column("target_type", sa.String(length=16), nullable=False),
        sa.Column("case_ids", sa.Text(), nullable=True),
        sa.Column("suite_id", sa.Integer(), nullable=True),
        sa.Column("env_id", sa.Integer(), nullable=True),
        sa.Column("browsers", sa.Text(), nullable=False),
        sa.Column("workers", sa.Integer(), nullable=False),
        sa.Column("enabled", sa.Integer(), nullable=False),
        sa.Column("next_run_at", sa.DateTime(), nullable=True),
        sa.Column("last_run_at", sa.DateTime(), nullable=True),
        sa.Column("last_record_id", sa.Integer(), nullable=True),
        sa.Column("last_status", sa.String(length=16), nullable=True),
        sa.Column("last_error", sa.Text(), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(["project_id"], ["projects.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["env_id"], ["environments.id"]),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_schedule_tasks_id", "schedule_tasks", ["id"])
    op.create_index("ix_schedule_tasks_project_id", "schedule_tasks", ["project_id"])
    op.create_index("ix_schedule_tasks_next_run_at", "schedule_tasks", ["next_run_at"])


def downgrade() -> None:
    op.drop_index("ix_schedule_tasks_next_run_at", table_name="schedule_tasks")
    op.drop_index("ix_schedule_tasks_project_id", table_name="schedule_tasks")
    op.drop_index("ix_schedule_tasks_id", table_name="schedule_tasks")
    op.drop_table("schedule_tasks")
