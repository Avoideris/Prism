"""Case folder tree and conservative classification of existing cases.

Revision ID: 0050_case_folders
Revises: 0046_perf_agent_ssh_hosts
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

from app.migration_guard import add_missing_columns, create_index_if_missing, has_table
from app.services.case_folders import DEFAULT_KEYWORDS, ambiguous_name, default_path

revision: str = "0050_case_folders"
down_revision: Union[str, None] = "0046_perf_agent_ssh_hosts"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    if not has_table("case_folders"):
        op.create_table(
            "case_folders",
            sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
            sa.Column("project_id", sa.Integer(), sa.ForeignKey("projects.id", ondelete="CASCADE"), nullable=False),
            sa.Column("parent_id", sa.Integer(), sa.ForeignKey("case_folders.id", ondelete="SET NULL"), nullable=True),
            sa.Column("name", sa.String(128), nullable=False),
            sa.Column("keywords", sa.Text(), nullable=False),
            sa.Column("created_at", sa.DateTime(), server_default=sa.func.now(), nullable=False),
            sa.Column("updated_at", sa.DateTime(), server_default=sa.func.now(), nullable=False),
        )
    for col in ("id", "project_id", "parent_id"):
        create_index_if_missing(f"ix_case_folders_{col}", "case_folders", [col])
    add_missing_columns(
        "test_cases",
        sa.Column("folder_id", sa.Integer(), sa.ForeignKey("case_folders.id", ondelete="SET NULL", name="fk_test_cases_folder_id_case_folders"), nullable=True)
    )
    create_index_if_missing("ix_test_cases_folder_id", "test_cases", ["folder_id"])
    # Case provenance remains part of the ordinary case-list contract after the workshop retires.
    add_missing_columns(
        "test_cases",
        sa.Column("source", sa.String(16), nullable=False, server_default="manual"),
        sa.Column("source_ref", sa.String(128), nullable=True),
    )
    create_index_if_missing("ix_test_cases_source", "test_cases", ["source"])

    import json

    conn = op.get_bind()
    rows = conn.execute(sa.text(
        "SELECT c.id, c.project_id, c.name "
        "FROM test_cases c WHERE c.folder_id IS NULL"
    )).all()
    folder_ids: dict[tuple[int, int | None, str], int] = {}
    for case_id, project_id, name in rows:
        if ambiguous_name(name):
            continue
        path = default_path(name)
        if path is None:
            continue
        parent_id = None
        for segment in path:
            key = (project_id, parent_id, segment)
            if key not in folder_ids:
                existing = conn.execute(sa.text(
                    "SELECT id FROM case_folders WHERE project_id=:pid AND name=:name "
                    "AND ((parent_id IS NULL AND :parent IS NULL) OR parent_id=:parent)"
                ), {"pid": project_id, "name": segment, "parent": parent_id}).scalar()
                if existing is None:
                    existing = conn.execute(sa.text(
                        "INSERT INTO case_folders (project_id, parent_id, name, keywords) "
                        "VALUES (:pid, :parent, :name, :keywords)"
                    ), {"pid": project_id, "parent": parent_id, "name": segment,
                        "keywords": json.dumps(DEFAULT_KEYWORDS[segment], ensure_ascii=False)}).lastrowid
                folder_ids[key] = existing
            parent_id = folder_ids[key]
        conn.execute(sa.text("UPDATE test_cases SET folder_id=:fid WHERE id=:id"), {"fid": parent_id, "id": case_id})


def downgrade() -> None:
    raise RuntimeError("迁移链只支持向前升级；恢复请使用部署前数据库备份")
