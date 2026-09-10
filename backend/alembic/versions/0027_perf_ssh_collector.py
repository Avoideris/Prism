"""perf plan ssh collector (SSH 通道采集被测端 CPU)

Revision ID: 0027_perf_ssh_collector
Revises: 0026_perf_sla_schedule_ci
Create Date: 2026-09-08

背景：CPU 采集此前只有 metrics_url 一条路（要求被测端先架好返回 {"cpu": x} 的
HTTP 端点）。被测服务器往往没有、也不该为一次压测开一个 HTTP 口——SSH 是运维
本来就开的通道，ip:22 + 账号/密码（或私钥）直连跑 top/uptime 取数即可。

四列全可空：不配 SSH 就走 metrics_url（二选一），既有行为零变化。
ssh_password_encrypted 走 core/crypto 的 Fernet（SECRET_KEY 派生，与 LLM Key/
被测库密码同机制）；支持私钥登录时此列留空。hostkey 校验默认关闭（被测端多为
内网动态机器，known_hosts 不可维护）——字段注释与文档都写明取舍。
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

revision: str = "0027_perf_ssh_collector"
down_revision: Union[str, None] = "0026_perf_sla_schedule_ci"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    from app.migration_guard import add_missing_columns

    add_missing_columns(
        "perf_plans",
        sa.Column("ssh_host", sa.String(length=255), nullable=True),
        sa.Column("ssh_port", sa.Integer(), nullable=True),
        sa.Column("ssh_username", sa.String(length=128), nullable=True),
        sa.Column("ssh_password_encrypted", sa.String(length=512), nullable=True),
    )


def downgrade() -> None:
    with op.batch_alter_table("perf_plans", schema=None) as batch_op:
        batch_op.drop_column("ssh_password_encrypted")
        batch_op.drop_column("ssh_username")
        batch_op.drop_column("ssh_port")
        batch_op.drop_column("ssh_host")
