"""Retire the legacy AI workshop while preserving reusable case credentials.

Revision ID: 0060_remove_ai_testing
Revises: 0059_skill_runs_artifact_versions
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

revision: str = "0060_remove_ai_testing"
down_revision: Union[str, None] = "0059_skill_runs_artifact_versions"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def _tables() -> set[str]:
    return set(sa.inspect(op.get_bind()).get_table_names())


def _create_credentials() -> None:
    tables = _tables()
    if "test_credentials" not in tables:
        op.create_table(
            "test_credentials",
            sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
            sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
            sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
            sa.Column("project_id", sa.Integer(), sa.ForeignKey("projects.id", ondelete="CASCADE"), nullable=False),
            sa.Column("label", sa.String(64), nullable=False, server_default="default"),
            sa.Column("username_encrypted", sa.Text(), nullable=False),
            sa.Column("password_encrypted", sa.Text(), nullable=False),
        )
        op.create_index("ix_test_credentials_id", "test_credentials", ["id"])
        op.create_index("ix_test_credentials_project_id", "test_credentials", ["project_id"])
    if "test_case_credentials" not in _tables():
        op.create_table(
            "test_case_credentials",
            sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
            sa.Column("case_id", sa.Integer(), sa.ForeignKey("test_cases.id", ondelete="CASCADE"), nullable=False),
            sa.Column("credential_id", sa.Integer(), sa.ForeignKey("test_credentials.id", ondelete="CASCADE"), nullable=False),
            sa.UniqueConstraint("case_id", name="uq_test_case_credentials_case_id"),
        )
        op.create_index("ix_test_case_credentials_id", "test_case_credentials", ["id"])
        op.create_index("ix_test_case_credentials_case_id", "test_case_credentials", ["case_id"])
        op.create_index("ix_test_case_credentials_credential_id", "test_case_credentials", ["credential_id"])


def _generalize_sqlite_credentials(credential_table: str, link_table: str) -> None:
    naming = {
        "fk": "fk_%(table_name)s_%(column_0_name)s_%(referred_table_name)s",
        "uq": "uq_%(table_name)s_%(column_0_name)s",
    }
    bind = op.get_bind()
    for table in (credential_table, link_table):
        inspector = sa.inspect(bind)
        foreign_keys = inspector.get_foreign_keys(table)
        unique_constraints = inspector.get_unique_constraints(table)
        indexes = inspector.get_indexes(table)
        unique_names = {uq.get("name") for uq in unique_constraints}
        columns = {c["name"] for c in inspector.get_columns(table)}
        reflect_args = ([sa.Column("label", sa.String(64), nullable=False, server_default=sa.text("'default'"))]
                        if table == credential_table else [])
        with op.batch_alter_table(table, recreate="always", naming_convention=naming, reflect_args=reflect_args) as batch:
            for fk in foreign_keys:
                cols = fk.get("constrained_columns") or []
                ref = fk.get("referred_table") or "unknown"
                name = fk.get("name") or f"fk_{table}_{cols[0] if cols else 'unknown'}_{ref}"
                batch.drop_constraint(name, type_="foreignkey")
            for uq in unique_constraints:
                cols = uq.get("column_names") or []
                name = uq.get("name") or f"uq_{table}_{cols[0] if cols else 'unknown'}"
                batch.drop_constraint(name, type_="unique")
            for idx in indexes:
                if idx.get("name") and idx["name"] not in unique_names:
                    batch.drop_index(idx["name"])
            if table == credential_table and "job_id" in columns:
                batch.drop_column("job_id")
            if table == credential_table:
                batch.create_foreign_key("fk_test_credentials_project_id_projects", "projects", ["project_id"], ["id"], ondelete="CASCADE")
            else:
                batch.create_foreign_key("fk_test_case_credentials_case_id_test_cases", "test_cases", ["case_id"], ["id"], ondelete="CASCADE")
                batch.create_foreign_key("fk_test_case_credentials_credential_id_test_credentials", "test_credentials", ["credential_id"], ["id"], ondelete="CASCADE")
                batch.create_unique_constraint("uq_test_case_credentials_case_id", ["case_id"])
    for table, col in ((credential_table, "id"), (credential_table, "project_id"), (link_table, "id"), (link_table, "case_id"), (link_table, "credential_id")):
        op.create_index(f"ix_{table}_{col}", table, [col])


def _generalize_existing_credentials() -> None:
    tables = _tables()
    old_cred, new_cred = "ai_test_credentials", "test_credentials"
    old_link, new_link = "ai_test_case_credentials", "test_case_credentials"
    legacy_present = old_cred in tables or old_link in tables
    if not legacy_present:
        if new_link in tables and new_cred not in tables:
            raise RuntimeError("Generic case-credential bindings exist without a credential table")
        if new_cred not in tables or new_link not in tables:
            _create_credentials()
        columns = {c["name"] for c in sa.inspect(op.get_bind()).get_columns(new_cred)}
        if "job_id" in columns:
            raise RuntimeError("Generic credential table still has job_id; refusing ambiguous migration")
        return
    if old_cred in tables and new_cred in tables:
        raise RuntimeError("Both legacy and generic credential tables exist; refusing ambiguous data merge")
    if old_link in tables and new_link in tables:
        raise RuntimeError("Both legacy and generic case-credential tables exist; refusing ambiguous data merge")
    if old_link in tables and old_cred not in tables and new_cred not in tables:
        raise RuntimeError("Legacy case-credential bindings exist without a credential table")
    if old_cred in tables:
        op.rename_table(old_cred, new_cred)
    if old_link in _tables():
        op.rename_table(old_link, new_link)
    if op.get_bind().dialect.name == "sqlite":
        _generalize_sqlite_credentials(new_cred, new_link)
        return

    tables = _tables()
    if new_cred not in tables and new_link in tables:
        raise RuntimeError("Case-credential bindings exist without a credential table")
    if new_cred not in tables and new_link not in tables:
        _create_credentials()
        return
    if new_link not in tables:
        _create_credentials()
        tables = _tables()

    bind = op.get_bind()
    inspector = sa.inspect(bind)
    # Remove all legacy FK names, then recreate the same deletion semantics under generic names.
    for table in (new_link, new_cred):
        for fk in sa.inspect(bind).get_foreign_keys(table):
            if fk.get("name"):
                op.drop_constraint(fk["name"], table, type_="foreignkey")
    # Drop legacy indices (including obsolete job/label uniqueness), then rebuild expected names.
    for table in (new_link, new_cred):
        unique_names = {uq.get("name") for uq in sa.inspect(bind).get_unique_constraints(table)}
        for idx in sa.inspect(bind).get_indexes(table):
            name = idx.get("name")
            if name and name not in unique_names and not idx.get("duplicates_constraint"):
                op.drop_index(name, table_name=table)
        for uq in sa.inspect(bind).get_unique_constraints(table):
            if uq.get("name"):
                op.drop_constraint(uq["name"], table, type_="unique")
    if any(c["name"] == "job_id" for c in sa.inspect(bind).get_columns(new_cred)):
        op.drop_column(new_cred, "job_id")

    op.create_foreign_key("fk_test_credentials_project_id_projects", new_cred, "projects", ["project_id"], ["id"], ondelete="CASCADE")
    op.create_foreign_key("fk_test_case_credentials_case_id_test_cases", new_link, "test_cases", ["case_id"], ["id"], ondelete="CASCADE")
    op.create_foreign_key("fk_test_case_credentials_credential_id_test_credentials", new_link, new_cred, ["credential_id"], ["id"], ondelete="CASCADE")
    for table, col in ((new_cred, "id"), (new_cred, "project_id"), (new_link, "id"), (new_link, "case_id"), (new_link, "credential_id")):
        op.create_index(f"ix_{table}_{col}", table, [col])
    op.create_unique_constraint("uq_test_case_credentials_case_id", new_link, ["case_id"])


def upgrade() -> None:
    _generalize_existing_credentials()
    tables = _tables()
    # The published ordinary cases and their source/source_ref provenance are deliberately retained.
    for table in ("ai_test_case_drafts", "ai_test_requirements", "ai_test_sources", "ai_test_jobs"):
        if table in tables:
            op.drop_table(table)
            tables.remove(table)
    if "menus" in tables:
        cols = {c["name"] for c in sa.inspect(op.get_bind()).get_columns("menus")}
        predicates = []
        if "path" in cols:
            predicates.append("path='/design/ai-testing'")
        if "page_key" in cols:
            predicates.append("page_key='design.ai-testing'")
        if predicates:
            op.get_bind().execute(sa.text("DELETE FROM menus WHERE " + " OR ".join(predicates)))


def downgrade() -> None:
    raise RuntimeError("Forward-only migration chain; restore the pre-migration database backup to roll back")
