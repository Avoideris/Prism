"""skills 导出配置：export_override 列 + app_settings 表

Revision ID: 0030_skill_export_settings
Revises: 0029_perf_ssh_key_path
Create Date: 2026-09-09

让"回复导出为 xlsx/docx/pdf/xmind"成为**平台通用能力**而不是逐技能定制：
- skills.export_override：技能级导出格式覆盖（JSON 数组；NULL=跟随全局默认）
- app_settings：应用级键值设置表，首键 skills.export_default_formats（全局默认）
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

revision: str = "0030_skill_export_settings"
down_revision: Union[str, None] = "0029_perf_ssh_key_path"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    from app.migration_guard import add_missing_columns

    add_missing_columns(
        "skills",
        sa.Column("export_override", sa.Text(), nullable=True),
    )
    # app_settings 表本身：create_all 会建，但 alembic 链上的老库要显式建。
    # 幂等：表已存在时跳过（检查 inspector，别赌异常类型）。
    conn = op.get_bind()
    inspector = sa.inspect(conn)
    if "app_settings" not in inspector.get_table_names():
        op.create_table(
            "app_settings",
            sa.Column("id", sa.Integer(), primary_key=True),
            sa.Column("key", sa.String(length=128), nullable=False),
            sa.Column("value", sa.Text(), nullable=True),
            sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
            sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        )
        op.create_index("ix_app_settings_key", "app_settings", ["key"], unique=True)


def downgrade() -> None:
    conn = op.get_bind()
    inspector = sa.inspect(conn)
    if "app_settings" in inspector.get_table_names():
        op.drop_index("ix_app_settings_key", table_name="app_settings")
        op.drop_table("app_settings")
    with op.batch_alter_table("skills", schema=None) as batch_op:
        batch_op.drop_column("export_override")
