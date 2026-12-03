"""Persist knowledge base background ingestion failures.

Revision ID: 0051_kb_document_ingest_error
Revises: 0050_case_folders
"""
from typing import Sequence, Union

import sqlalchemy as sa

from app.migration_guard import add_missing_columns

revision: str = "0051_kb_document_ingest_error"
down_revision: Union[str, None] = "0050_case_folders"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    add_missing_columns("kb_documents", sa.Column("ingest_error", sa.String(1024), nullable=True))


def downgrade() -> None:
    raise RuntimeError("Forward-only migration chain; restore a database backup for rollback")
