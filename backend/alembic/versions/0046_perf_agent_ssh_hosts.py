"""perf_agent_hosts: SSH 托管施压机

Revision ID: 0046_perf_agent_ssh_hosts
Revises: 0045_perf_agents
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

from app.migration_guard import has_table

revision: str = "0046_perf_agent_ssh_hosts"
down_revision: Union[str, None] = "0045_perf_agents"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    if has_table("perf_agent_hosts"):
        return
    op.create_table(
        "perf_agent_hosts",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("name", sa.String(length=128), nullable=False),
        sa.Column("host", sa.String(length=255), nullable=False),
        sa.Column("port", sa.Integer(), nullable=False),
        sa.Column("username", sa.String(length=128), nullable=False),
        sa.Column("password_encrypted", sa.Text(), nullable=False),
        sa.Column("ssh_status", sa.String(length=16), nullable=False),
        sa.Column("deploy_status", sa.String(length=24), nullable=False),
        sa.Column("ssh_latency_ms", sa.Integer(), nullable=True),
        sa.Column("last_ssh_check_at", sa.DateTime(), nullable=True),
        sa.Column("last_deployed_at", sa.DateTime(), nullable=True),
        sa.Column("last_error", sa.Text(), nullable=True),
        sa.Column("host_key_fingerprint", sa.String(length=160), nullable=True),
        sa.Column("created_by", sa.Integer(), nullable=True),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_perf_agent_hosts_id", "perf_agent_hosts", ["id"])
    op.create_index(
        "ix_perf_agent_hosts_name", "perf_agent_hosts", ["name"], unique=True
    )
    op.create_index("ix_perf_agent_hosts_host", "perf_agent_hosts", ["host"])
    op.create_index(
        "ix_perf_agent_hosts_ssh_status", "perf_agent_hosts", ["ssh_status"]
    )
    op.create_index(
        "ix_perf_agent_hosts_deploy_status", "perf_agent_hosts", ["deploy_status"]
    )
    op.create_index(
        "ix_perf_agent_hosts_last_ssh_check_at",
        "perf_agent_hosts",
        ["last_ssh_check_at"],
    )
    op.create_index(
        "ix_perf_agent_hosts_created_by", "perf_agent_hosts", ["created_by"]
    )


def downgrade() -> None:
    if not has_table("perf_agent_hosts"):
        return
    for name in (
        "ix_perf_agent_hosts_created_by",
        "ix_perf_agent_hosts_last_ssh_check_at",
        "ix_perf_agent_hosts_deploy_status",
        "ix_perf_agent_hosts_ssh_status",
        "ix_perf_agent_hosts_host",
        "ix_perf_agent_hosts_name",
        "ix_perf_agent_hosts_id",
    ):
        op.drop_index(name, table_name="perf_agent_hosts")
    op.drop_table("perf_agent_hosts")
