"""execution_records: 异步执行的持久化队列字段

Revision ID: 0033_execution_queue
Revises: 0032_perf_pre_mode
Create Date: 2026-09-13

`POST /execution/run-async` 此前用 `asyncio.create_task` 把执行丢到后台，那是**单进程
内存态**：进程一重启任务就没了，记录永远停在 `running`——前端日志面板一直转圈、站内
/站外通知永远不发、SLA 永远不判。这次把「待跑的任务」落库，重启后能恢复。

`execution_records` 这张表**同时就是队列**，不另起 `execution_jobs`：

  - 队列项与执行结果本就是同一实体的两个阶段，分开会让「这条记录排没排上队」变成
    一次 join，而 SSE 总线、记录列表、通知归属全都已经以 `record_id` 为键；
  - `status` 增加取值 `queued`（异步执行的起始态），消费循环认领时推进到 `running`。

新增六列，**全部可空或有默认值，无需存量回填**：

  - plan_args：`build_plan` 入参的 JSON（case_ids/suite_id/env_id）。不存 ExecPlan 本身
    ——那里面挂着请求会话查出来的 ORM 对象，会话一关就是过期实例。
  - workers：并发数，独立成列（RunRequest 的一等参数，1~16）。
  - run_user_id：触发人。原先不记触发人，站内通知归属靠请求顺参数传；异步执行横跨
    进程重启，参数传丢通知就变广播，故必须落库。
  - attempts：已尝试次数（认领时 +1）。重试上限与退避据此判定。
  - next_attempt_at：下次可认领时刻（UTC）。None = 立即可领；重试时设为 now + 指数退避，
    避免基础设施刚坏就原地疯狂重试把日志刷满。
  - error：基础设施失败原因。与 notes（计划期提示）分开，两种信息不互相淹没。

`status` 的列类型不变（String(16)），因此**不涉及 DDL 变更**；老库里的 `pending` 行
不进队列（消费循环只认 `queued`），语义与改动前一致。

开发库由 main.py 的 `_heal_missing_columns` 在重启时自动补出同几列，本迁移是生产口径。
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "0033_execution_queue"
down_revision: Union[str, None] = "0032_perf_pre_mode"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    from app.migration_guard import add_missing_columns, create_index_if_missing

    add_missing_columns(
        "execution_records",
        sa.Column("plan_args", sa.Text(), nullable=True),
        sa.Column("workers", sa.Integer(), nullable=False, server_default="1"),
        sa.Column("run_user_id", sa.Integer(), nullable=True),
        sa.Column("attempts", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("next_attempt_at", sa.DateTime(), nullable=True),
        sa.Column("error", sa.Text(), nullable=True),
    )
    # 索引单独判：`_heal_missing_columns` 只补列、不补索引，老开发库上会出现
    # "列在、索引不在"（见 app/migration_guard.py 模块 docstring 的同形坑）。
    create_index_if_missing(
        "ix_execution_records_next_attempt_at", "execution_records", ["next_attempt_at"]
    )


def downgrade() -> None:
    bind = op.get_bind()
    if bind.dialect.name != "mysql":
        # 仅 SQLite 需要这步：batch_alter_table 重建表时会把现存索引原样重建，而索引
        # 还指着正要删的列——不先删就是 "no such column: next_attempt_at"。
        # MySQL 上删列会自动带走只引用它的索引，且 DROP INDEX 没有 IF EXISTS 语法。
        op.execute("DROP INDEX IF EXISTS ix_execution_records_next_attempt_at")
    with op.batch_alter_table("execution_records", schema=None) as batch_op:
        batch_op.drop_column("error")
        batch_op.drop_column("next_attempt_at")
        batch_op.drop_column("attempts")
        batch_op.drop_column("run_user_id")
        batch_op.drop_column("workers")
        batch_op.drop_column("plan_args")
