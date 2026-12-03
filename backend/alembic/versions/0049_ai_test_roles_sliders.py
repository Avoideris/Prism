"""Role-labelled AI credentials and generated draft grouping.

Revision ID: 0049_ai_test_roles_sliders
Revises: 0048_ai_test_smoke_workflow
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

from app.migration_guard import add_missing_columns, create_index_if_missing, has_column


revision: str = "0049_ai_test_roles_sliders"
down_revision: Union[str, None] = "0048_ai_test_smoke_workflow"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    add_missing_columns(
        "ai_test_credentials",
        sa.Column("label", sa.String(64), nullable=False, server_default="default"),
    )
    create_index_if_missing(
        "uq_ai_test_credentials_job_label", "ai_test_credentials", ["job_id", "label"], unique=True
    )
    add_missing_columns(
        "ai_test_case_drafts",
        sa.Column("role_label", sa.String(64), nullable=True),
        sa.Column("module_name", sa.String(128), nullable=False, server_default="通用"),
    )


def downgrade() -> None:
    with op.batch_alter_table("ai_test_case_drafts") as batch:
        if has_column("ai_test_case_drafts", "role_label"):
            batch.drop_column("role_label")
        if has_column("ai_test_case_drafts", "module_name"):
            batch.drop_column("module_name")
    op.drop_index("uq_ai_test_credentials_job_label", table_name="ai_test_credentials")
    with op.batch_alter_table("ai_test_credentials") as batch:
        batch.drop_column("label")
