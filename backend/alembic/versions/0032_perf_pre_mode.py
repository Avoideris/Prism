"""perf_thread_groups: pre_mode 列（前置条件执行时机）

Revision ID: 0032_perf_pre_mode
Revises: 0031_test_script_source
Create Date: 2026-09-10

压测的前置条件此前只有 on_start 语义（每个虚拟用户开跑前一次），而自动化那条路是
每次引用都跑一次。差异对普通登录态无害（token 本就该复用），但对**一次性凭据**
是致命的：验证码 / nonce / 一次性 token 在第二个请求起就已被消费，服务端回业务
错误码而 HTTP 仍是 200，平台于是记 0% 错误率——压出来的是"验证码校验失败的
快速返回路径"，不是登录接口的真实容量。

`pre_mode` 默认 `on_start`——旧行、新建线程组行为逐字节不变；`per_request` 必须
显式开启（改成每请求重登录会让既有场景性能雪崩，不能靠默认值替用户做这个决定）。

无存量回填：`on_start` 就是既有行为，补出来的列天然正确。
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "0032_perf_pre_mode"
down_revision: Union[str, None] = "0031_test_script_source"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    from app.migration_guard import add_missing_columns

    add_missing_columns(
        "perf_thread_groups",
        sa.Column(
            "pre_mode",
            sa.String(length=16),
            nullable=False,
            server_default="on_start",
        ),
    )


def downgrade() -> None:
    with op.batch_alter_table("perf_thread_groups", schema=None) as batch_op:
        batch_op.drop_column("pre_mode")
