"""decouple skill artifacts session_id to SET NULL on session delete

Revision ID: 0004_artifact_session_setnull
Revises: 0003_perf_metrics_url
Create Date: 2026-08-04
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "0004_artifact_session_setnull"
down_revision: Union[str, None] = "0003_perf_metrics_url"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    # 基线 §3.4：删除会话不影响 Skills 产物。把 session_id 外键改为 ondelete=SET NULL。
    # SQLite/MySQL 上需要重建外键约束；batch_alter_table 处理 SQLite 的 ALTER 限制。
    with op.batch_alter_table("skill_artifacts", schema=None) as batch_op:
        batch_op.drop_constraint("skill_artifacts_session_id_fkey", type_="foreignkey")
        batch_op.create_foreign_key(
            "skill_artifacts_session_id_fkey",
            "chat_sessions",
            ["session_id"],
            ["id"],
            ondelete="SET NULL",
        )


def downgrade() -> None:
    with op.batch_alter_table("skill_artifacts", schema=None) as batch_op:
        batch_op.drop_constraint("skill_artifacts_session_id_fkey", type_="foreignkey")
        batch_op.create_foreign_key(
            "skill_artifacts_session_id_fkey",
            "chat_sessions",
            ["session_id"],
            ["id"],
        )
