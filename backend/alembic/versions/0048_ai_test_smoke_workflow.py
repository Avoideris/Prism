"""Encrypted AI test credentials and staged smoke execution.

Revision ID: 0048_ai_test_smoke_workflow
Revises: 0047_ai_test_factory
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

from app.migration_guard import add_missing_columns, create_index_if_missing, fk_ondelete, has_table


revision: str = "0048_ai_test_smoke_workflow"
down_revision: Union[str, None] = "0047_ai_test_factory"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    add_missing_columns(
        "ai_test_jobs",
        sa.Column("test_context", sa.Text(), nullable=True),
        sa.Column("workflow_mode", sa.String(16), nullable=False, server_default="legacy"),
        sa.Column("phase", sa.String(16), nullable=False, server_default="legacy"),
        sa.Column("smoke_record_id", sa.Integer(), sa.ForeignKey("execution_records.id", ondelete="SET NULL", name="fk_ai_test_jobs_smoke_record"), nullable=True),
    )
    create_index_if_missing("ix_ai_test_jobs_smoke_record_id", "ai_test_jobs", ["smoke_record_id"])
    add_missing_columns(
        "ai_test_case_drafts",
        sa.Column("phase", sa.String(16), nullable=False, server_default="legacy"),
    )
    create_index_if_missing("ix_ai_test_case_drafts_phase", "ai_test_case_drafts", ["phase"])
    if not has_table("ai_test_credentials"):
        op.create_table(
            "ai_test_credentials",
            sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
            sa.Column("project_id", sa.Integer(), sa.ForeignKey("projects.id", ondelete="CASCADE"), nullable=False),
            sa.Column("job_id", sa.Integer(), sa.ForeignKey("ai_test_jobs.id", ondelete="SET NULL"), nullable=True),
            sa.Column("username_encrypted", sa.Text(), nullable=False),
            sa.Column("password_encrypted", sa.Text(), nullable=False),
            sa.Column("created_at", sa.DateTime(), server_default=sa.func.now(), nullable=False),
            sa.Column("updated_at", sa.DateTime(), server_default=sa.func.now(), nullable=False),
        )
    for col in ("id", "project_id", "job_id"):
        create_index_if_missing(f"ix_ai_test_credentials_{col}", "ai_test_credentials", [col])
    if not has_table("ai_test_case_credentials"):
        op.create_table(
            "ai_test_case_credentials",
            sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
            sa.Column("case_id", sa.Integer(), sa.ForeignKey("test_cases.id", ondelete="CASCADE"), nullable=False),
            sa.Column("credential_id", sa.Integer(), sa.ForeignKey("ai_test_credentials.id", ondelete="CASCADE"), nullable=False),
            sa.UniqueConstraint("case_id", name="uq_ai_test_case_credentials_case_id"),
        )
    for col in ("id", "case_id", "credential_id"):
        create_index_if_missing(f"ix_ai_test_case_credentials_{col}", "ai_test_case_credentials", [col])


def downgrade() -> None:
    op.drop_index("ix_ai_test_case_drafts_phase", table_name="ai_test_case_drafts")
    with op.batch_alter_table("ai_test_case_drafts") as batch:
        batch.drop_column("phase")
    for table in ("ai_test_case_credentials", "ai_test_credentials"):
        if has_table(table):
            op.drop_table(table)
    op.drop_index("ix_ai_test_jobs_smoke_record_id", table_name="ai_test_jobs")
    with op.batch_alter_table("ai_test_jobs") as batch:
        if op.get_bind().dialect.name != "sqlite" and fk_ondelete("ai_test_jobs", "smoke_record_id") == "SET NULL":
            batch.drop_constraint("fk_ai_test_jobs_smoke_record", type_="foreignkey")
        for col in ("smoke_record_id", "phase", "workflow_mode", "test_context"):
            batch.drop_column(col)
