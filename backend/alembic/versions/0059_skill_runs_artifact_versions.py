"""Persist Skill runs and artifact version links.

Revision ID: 0059_skill_runs_artifact_versions
Revises: 0058_artifact_message
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

revision: str = "0059_skill_runs_artifact_versions"
down_revision: Union[str, None] = "0058_artifact_message"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    if "skill_runs" not in inspector.get_table_names():
        op.create_table(
            "skill_runs",
            sa.Column("id", sa.Integer(), primary_key=True),
            sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
            sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
            sa.Column("skill_id", sa.Integer(), sa.ForeignKey("skills.id", ondelete="SET NULL"), nullable=True),
            sa.Column("session_id", sa.Integer(), sa.ForeignKey("chat_sessions.id", ondelete="SET NULL"), nullable=True),
            sa.Column("user_id", sa.Integer(), sa.ForeignKey("users.id", ondelete="SET NULL"), nullable=True),
            sa.Column("status", sa.String(16), nullable=False, server_default="running"),
            sa.Column("input_json", sa.Text(), nullable=True),
            sa.Column("output", sa.Text(), nullable=True),
            sa.Column("error", sa.Text(), nullable=True),
            sa.Column("exit_code", sa.Integer(), nullable=True),
            sa.Column("duration_ms", sa.Integer(), nullable=True),
            sa.Column("finished_at", sa.DateTime(timezone=True), nullable=True),
        )
        for col in ("skill_id", "session_id", "user_id"):
            op.create_index(f"ix_skill_runs_{col}", "skill_runs", [col])
    inspector = sa.inspect(bind)
    columns = {c["name"] for c in inspector.get_columns("skill_artifacts")}
    if "version_of_id" not in columns:
        with op.batch_alter_table("skill_artifacts") as batch:
            batch.add_column(sa.Column("version_of_id", sa.Integer(), nullable=True))
            batch.create_foreign_key("fk_skill_artifacts_version_of_id", "skill_artifacts", ["version_of_id"], ["id"], ondelete="SET NULL")
            batch.create_index("ix_skill_artifacts_version_of_id", ["version_of_id"])
    if "version_no" not in columns:
        with op.batch_alter_table("skill_artifacts") as batch:
            batch.add_column(sa.Column("version_no", sa.Integer(), nullable=False, server_default="1"))


def downgrade() -> None:
    raise RuntimeError("Forward-only migration chain; restore a database backup for rollback")
