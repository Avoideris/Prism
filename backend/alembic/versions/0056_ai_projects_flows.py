"""Add AI projects / flows tables and project_id/flow_id on ai_chat_tasks.

Revision ID: 0056_ai_projects_flows
Revises: 0055_ai_experts_tasks
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

revision: str = "0056_ai_projects_flows"
down_revision: Union[str, None] = "0055_ai_experts_tasks"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    if not inspector.has_table("ai_projects"):
        op.create_table(
            "ai_projects",
            sa.Column("name", sa.String(128), nullable=False),
            sa.Column("description", sa.Text(), nullable=True),
            sa.Column("status", sa.String(16), nullable=False, server_default="active"),
            sa.Column(
                "created_by",
                sa.Integer(),
                sa.ForeignKey("users.id", ondelete="SET NULL"),
                nullable=True,
            ),
            sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
            sa.Column("created_at", sa.DateTime(), nullable=False, server_default=sa.func.now()),
            sa.Column("updated_at", sa.DateTime(), nullable=False, server_default=sa.func.now()),
        )
        op.create_index("ix_ai_projects_id", "ai_projects", ["id"])
        op.create_index("ix_ai_projects_created_by", "ai_projects", ["created_by"])
    if not inspector.has_table("ai_flows"):
        op.create_table(
            "ai_flows",
            sa.Column("name", sa.String(128), nullable=False),
            sa.Column("description", sa.Text(), nullable=True),
            sa.Column("steps_json", sa.Text(), nullable=False),
            sa.Column(
                "created_by",
                sa.Integer(),
                sa.ForeignKey("users.id", ondelete="SET NULL"),
                nullable=True,
            ),
            sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
            sa.Column("created_at", sa.DateTime(), nullable=False, server_default=sa.func.now()),
            sa.Column("updated_at", sa.DateTime(), nullable=False, server_default=sa.func.now()),
        )
        op.create_index("ix_ai_flows_id", "ai_flows", ["id"])
        op.create_index("ix_ai_flows_created_by", "ai_flows", ["created_by"])
    cols = {c["name"] for c in inspector.get_columns("ai_chat_tasks")}
    # 注意：SQLite 不支持 ALTER ADD 带 FK 约束，这里只加普通列 + 索引；
    # 引用完整性由应用层维护（删除项目/流程时任务置空）。
    if "project_id" not in cols:
        op.add_column("ai_chat_tasks", sa.Column("project_id", sa.Integer(), nullable=True))
        op.create_index("ix_ai_chat_tasks_project_id", "ai_chat_tasks", ["project_id"])
    if "flow_id" not in cols:
        op.add_column("ai_chat_tasks", sa.Column("flow_id", sa.Integer(), nullable=True))
        op.create_index("ix_ai_chat_tasks_flow_id", "ai_chat_tasks", ["flow_id"])
    # 「AI 协同项目」菜单：挂在与 ai.chat 同一个父分组下（幂等，已存在则跳过）。
    conn = bind
    parent = conn.execute(
        sa.text("SELECT parent_id FROM menus WHERE page_key = 'ai.chat' LIMIT 1")
    ).scalar()
    if parent is not None:
        exists = conn.execute(
            sa.text("SELECT id FROM menus WHERE page_key = 'ai.projects' LIMIT 1")
        ).scalar()
        if exists is None:
            conn.execute(
                sa.text(
                    "INSERT INTO menus (parent_id, title, path, page_key, icon, sort_order, "
                    "required_permission, is_visible, created_at, updated_at) VALUES "
                    "(:p, 'AI 协同项目', '/ai/projects', 'ai.projects', 'Users', 35, 'ai:manage', 1, "
                    "CURRENT_TIMESTAMP, CURRENT_TIMESTAMP)"
                ),
                {"p": parent},
            )


def downgrade() -> None:
    raise RuntimeError(
        "Forward-only migration chain; restore a database backup for rollback"
    )
