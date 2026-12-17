"""Persist AI-published case requirement traceability.

Revision ID: 0061_ai_case_traceability
Revises: 0060_remove_ai_testing
"""
from typing import Sequence, Union
from alembic import op
import sqlalchemy as sa
revision: str = "0061_ai_case_traceability"
down_revision: Union[str, None] = "0060_remove_ai_testing"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

def upgrade() -> None:
    bind = op.get_bind()
    tables = set(sa.inspect(bind).get_table_names())
    if "ai_case_requirements" not in tables:
        op.create_table(
            "ai_case_requirements",
            sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
            sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
            sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
            sa.Column("project_id", sa.Integer(), sa.ForeignKey("projects.id", ondelete="CASCADE"), nullable=False),
            sa.Column("source_digest", sa.String(64), nullable=False),
            sa.Column("requirement_key", sa.String(64), nullable=False),
            sa.Column("module", sa.String(128), nullable=False, server_default="通用"),
            sa.Column("title", sa.String(255), nullable=False),
            sa.Column("description", sa.Text(), nullable=False),
            sa.Column("acceptance_json", sa.Text(), nullable=False),
            sa.Column("evidence", sa.Text(), nullable=False),
            sa.UniqueConstraint("project_id", "source_digest", "requirement_key", name="uq_ai_case_requirements_source_key"),
        )
        op.create_index("ix_ai_case_requirements_project_id", "ai_case_requirements", ["project_id"])
        op.create_index("ix_ai_case_requirements_source_digest", "ai_case_requirements", ["source_digest"])
    columns = {c["name"] for c in sa.inspect(bind).get_columns("test_cases")}
    if "ai_requirement_id" not in columns:
        with op.batch_alter_table("test_cases") as batch:
            batch.add_column(sa.Column("ai_requirement_id", sa.Integer(), nullable=True))
            batch.create_foreign_key("fk_test_cases_ai_requirement_id_ai_case_requirements", "ai_case_requirements", ["ai_requirement_id"], ["id"], ondelete="SET NULL")
            batch.create_index("ix_test_cases_ai_requirement_id", ["ai_requirement_id"])

def downgrade() -> None:
    raise RuntimeError("Forward-only migration chain; restore a database backup for rollback")
