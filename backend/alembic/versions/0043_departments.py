"""departments 部门表 + users/projects 外键

用户体系加部门维度：不同部门管理不同的项目（项目下的环境、数据库连接等
资源随项目隔离——它们挂在 project 下，不重复挂部门）。

- departments：部门 CRUD（name 唯一 / description / sort_order）
- users.department_id：用户属于哪个部门（NULL = 未分配）
- projects.department_id：项目归属部门（NULL = 未分配；与 owner_id 并存，
  普通用户可见"自己创建的 + 本部门的"）
"""
from typing import Sequence, Union

import sqlalchemy as sa

revision: str = "0043_departments"
down_revision: Union[str, None] = "0042_llm_config_owner"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    from alembic import op

    # 部门表：先建表再建唯一索引（幂等：表存在会抛，吞掉）
    try:
        op.create_table(
            "departments",
            sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
            sa.Column("name", sa.String(64), nullable=False),
            sa.Column("description", sa.String(255), nullable=True),
            sa.Column("sort_order", sa.Integer(), nullable=False, server_default="0"),
            sa.Column("created_at", sa.DateTime(), nullable=False, server_default=sa.text("CURRENT_TIMESTAMP")),
            sa.Column("updated_at", sa.DateTime(), nullable=False, server_default=sa.text("CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP")),
        )
    except Exception:
        pass
    try:
        op.create_index("ix_departments_name", "departments", ["name"], unique=True)
    except Exception:
        pass

    from app.migration_guard import add_missing_columns

    add_missing_columns(
        "users",
        sa.Column("department_id", sa.Integer(), nullable=True),
    )
    add_missing_columns(
        "projects",
        sa.Column("department_id", sa.Integer(), nullable=True),
    )


def downgrade() -> None:
    from alembic import op

    with op.batch_alter_table("users", schema=None) as batch_op:
        batch_op.drop_column("department_id")
    with op.batch_alter_table("projects", schema=None) as batch_op:
        batch_op.drop_column("department_id")
    op.drop_table("departments")
