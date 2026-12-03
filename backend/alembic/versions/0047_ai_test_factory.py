"""AI 测试工坊与用例来源追踪。

Revision ID: 0047_ai_test_factory
Revises: 0046_perf_agent_ssh_hosts
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import mysql

from app.migration_guard import add_missing_columns, create_index_if_missing, has_column, has_table


revision: str = "0047_ai_test_factory"
down_revision: Union[str, None] = "0046_perf_agent_ssh_hosts"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

LONG_TEXT = sa.Text().with_variant(mysql.LONGTEXT(), "mysql")


def upgrade() -> None:
    add_missing_columns(
        "test_cases",
        sa.Column("source", sa.String(length=16), nullable=False, server_default="manual"),
        sa.Column("source_ref", sa.String(length=128), nullable=True),
    )
    create_index_if_missing("ix_test_cases_source", "test_cases", ["source"])

    if not has_table("ai_test_jobs"):
        op.create_table(
            "ai_test_jobs",
            sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
            sa.Column("project_id", sa.Integer(), nullable=False),
            sa.Column("created_by", sa.Integer(), nullable=False),
            sa.Column("llm_config_id", sa.Integer(), nullable=True),
            sa.Column("name", sa.String(length=255), nullable=False),
            sa.Column("scope", sa.String(length=16), nullable=False),
            sa.Column("coverage", sa.String(length=16), nullable=False),
            sa.Column("status", sa.String(length=24), nullable=False),
            sa.Column("stage", sa.String(length=32), nullable=False),
            sa.Column("progress", sa.Integer(), nullable=False),
            sa.Column("project_url", sa.String(length=2048), nullable=True),
            sa.Column("skill_names", sa.Text(), nullable=True),
            sa.Column("options_json", sa.Text(), nullable=True),
            sa.Column("source_summary", LONG_TEXT, nullable=True),
            sa.Column("usage_json", sa.Text(), nullable=True),
            sa.Column("error", LONG_TEXT, nullable=True),
            sa.Column("cancel_requested", sa.Integer(), nullable=False),
            sa.Column("started_at", sa.DateTime(), nullable=True),
            sa.Column("completed_at", sa.DateTime(), nullable=True),
            sa.Column("created_at", sa.DateTime(), nullable=False),
            sa.Column("updated_at", sa.DateTime(), nullable=False),
            sa.ForeignKeyConstraint(["created_by"], ["users.id"]),
            sa.ForeignKeyConstraint(["llm_config_id"], ["llm_configs.id"], ondelete="SET NULL"),
            sa.ForeignKeyConstraint(["project_id"], ["projects.id"], ondelete="CASCADE"),
            sa.PrimaryKeyConstraint("id"),
        )
        op.create_index("ix_ai_test_jobs_project_id", "ai_test_jobs", ["project_id"])
        op.create_index("ix_ai_test_jobs_created_by", "ai_test_jobs", ["created_by"])
        op.create_index("ix_ai_test_jobs_llm_config_id", "ai_test_jobs", ["llm_config_id"])
        op.create_index("ix_ai_test_jobs_status", "ai_test_jobs", ["status"])

    if not has_table("ai_test_sources"):
        op.create_table(
            "ai_test_sources",
            sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
            sa.Column("job_id", sa.Integer(), nullable=False),
            sa.Column("source_type", sa.String(length=24), nullable=False),
            sa.Column("name", sa.String(length=512), nullable=False),
            sa.Column("url", sa.String(length=2048), nullable=True),
            sa.Column("file_path", sa.String(length=1024), nullable=True),
            sa.Column("content", LONG_TEXT, nullable=False),
            sa.Column("content_sha256", sa.String(length=64), nullable=False),
            sa.Column("parser", sa.String(length=64), nullable=True),
            sa.Column("notes", sa.Text(), nullable=True),
            sa.Column("created_at", sa.DateTime(), nullable=False),
            sa.Column("updated_at", sa.DateTime(), nullable=False),
            sa.ForeignKeyConstraint(["job_id"], ["ai_test_jobs.id"], ondelete="CASCADE"),
            sa.PrimaryKeyConstraint("id"),
        )
        op.create_index("ix_ai_test_sources_job_id", "ai_test_sources", ["job_id"])
        op.create_index("ix_ai_test_sources_content_sha256", "ai_test_sources", ["content_sha256"])

    if not has_table("ai_test_requirements"):
        op.create_table(
            "ai_test_requirements",
            sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
            sa.Column("job_id", sa.Integer(), nullable=False),
            sa.Column("requirement_key", sa.String(length=64), nullable=False),
            sa.Column("title", sa.String(length=255), nullable=False),
            sa.Column("description", LONG_TEXT, nullable=True),
            sa.Column("priority", sa.String(length=16), nullable=False),
            sa.Column("source_ref", sa.String(length=512), nullable=True),
            sa.Column("rules_json", LONG_TEXT, nullable=True),
            sa.Column("sort_order", sa.Integer(), nullable=False),
            sa.Column("created_at", sa.DateTime(), nullable=False),
            sa.Column("updated_at", sa.DateTime(), nullable=False),
            sa.ForeignKeyConstraint(["job_id"], ["ai_test_jobs.id"], ondelete="CASCADE"),
            sa.PrimaryKeyConstraint("id"),
        )
        op.create_index("ix_ai_test_requirements_job_id", "ai_test_requirements", ["job_id"])
        op.create_index("ix_ai_test_requirements_requirement_key", "ai_test_requirements", ["requirement_key"])

    if not has_table("ai_test_case_drafts"):
        op.create_table(
            "ai_test_case_drafts",
            sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
            sa.Column("job_id", sa.Integer(), nullable=False),
            sa.Column("project_id", sa.Integer(), nullable=False),
            sa.Column("name", sa.String(length=255), nullable=False),
            sa.Column("case_type", sa.String(length=16), nullable=False),
            sa.Column("review_status", sa.String(length=16), nullable=False),
            sa.Column("confidence", sa.Float(), nullable=True),
            sa.Column("requirement_keys", sa.Text(), nullable=True),
            sa.Column("rationale", LONG_TEXT, nullable=True),
            sa.Column("payload_json", LONG_TEXT, nullable=False),
            sa.Column("source_refs", LONG_TEXT, nullable=True),
            sa.Column("validation_error", sa.Text(), nullable=True),
            sa.Column("published_case_id", sa.Integer(), nullable=True),
            sa.Column("created_at", sa.DateTime(), nullable=False),
            sa.Column("updated_at", sa.DateTime(), nullable=False),
            sa.ForeignKeyConstraint(["job_id"], ["ai_test_jobs.id"], ondelete="CASCADE"),
            sa.ForeignKeyConstraint(["project_id"], ["projects.id"], ondelete="CASCADE"),
            sa.ForeignKeyConstraint(["published_case_id"], ["test_cases.id"], ondelete="SET NULL"),
            sa.PrimaryKeyConstraint("id"),
        )
        op.create_index("ix_ai_test_case_drafts_job_id", "ai_test_case_drafts", ["job_id"])
        op.create_index("ix_ai_test_case_drafts_project_id", "ai_test_case_drafts", ["project_id"])
        op.create_index("ix_ai_test_case_drafts_name", "ai_test_case_drafts", ["name"])
        op.create_index("ix_ai_test_case_drafts_case_type", "ai_test_case_drafts", ["case_type"])
        op.create_index("ix_ai_test_case_drafts_review_status", "ai_test_case_drafts", ["review_status"])
        op.create_index("ix_ai_test_case_drafts_published_case_id", "ai_test_case_drafts", ["published_case_id"])


def downgrade() -> None:
    for table in ("ai_test_case_drafts", "ai_test_requirements", "ai_test_sources", "ai_test_jobs"):
        if has_table(table):
            op.drop_table(table)
    drop_source = has_column("test_cases", "source")
    drop_source_ref = has_column("test_cases", "source_ref")
    if drop_source:
        with op.batch_alter_table("test_cases") as batch:
            if drop_source_ref:
                batch.drop_column("source_ref")
            batch.drop_column("source")
