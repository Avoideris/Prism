"""perf plan ssh key path (私钥文件路径登录)

Revision ID: 0029_perf_ssh_key_path
Revises: 0028_perf_group_stages
Create Date: 2026-09-09

SSH 采集通道补私钥登录：ssh_key_path 存**后端服务器本地**的私钥文件路径
（asyncssh client_keys 直接读，密钥本体不进库不进网）。与密码列二选一；
都配时密钥优先。
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

revision: str = "0029_perf_ssh_key_path"
down_revision: Union[str, None] = "0028_perf_group_stages"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    from app.migration_guard import add_missing_columns

    add_missing_columns(
        "perf_plans",
        sa.Column("ssh_key_path", sa.String(length=512), nullable=True),
    )


def downgrade() -> None:
    with op.batch_alter_table("perf_plans", schema=None) as batch_op:
        batch_op.drop_column("ssh_key_path")
