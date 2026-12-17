"""Persist user feedback and confirmed acceptance coverage for AI cases.

Revision ID: 0062_ai_case_feedback
Revises: 0061_ai_case_traceability
"""
from typing import Sequence, Union
from alembic import op
import sqlalchemy as sa

revision: str = "0062_ai_case_feedback"
down_revision: Union[str, None] = "0061_ai_case_traceability"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    if "ai_case_feedback" in sa.inspect(op.get_bind()).get_table_names():
        return
    op.create_table(
        "ai_case_feedback",
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("case_id", sa.Integer(), sa.ForeignKey("test_cases.id", ondelete="CASCADE"), nullable=False),
        sa.Column("project_id", sa.Integer(), sa.ForeignKey("projects.id", ondelete="CASCADE"), nullable=False),
        sa.Column("user_id", sa.Integer(), sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False),
        sa.Column("verdict", sa.String(24), nullable=False),
        sa.Column("covered_acceptance_json", sa.Text(), nullable=False),
        sa.Column("note", sa.Text(), nullable=False),
        sa.Column("duplicate_of_case_id", sa.Integer(), sa.ForeignKey("test_cases.id", ondelete="SET NULL"), nullable=True),
        sa.UniqueConstraint("case_id", "user_id", name="uq_ai_case_feedback_case_user"),
        sa.CheckConstraint("verdict IN ('accepted','needs_revision','duplicate')", name="ck_ai_case_feedback_verdict"),
    )
    op.create_index("ix_ai_case_feedback_case_id", "ai_case_feedback", ["case_id"])
    op.create_index("ix_ai_case_feedback_project_id", "ai_case_feedback", ["project_id"])
    op.create_index("ix_ai_case_feedback_user_id", "ai_case_feedback", ["user_id"])


def downgrade() -> None:
    raise RuntimeError("Forward-only migration chain; restore a database backup for rollback")
