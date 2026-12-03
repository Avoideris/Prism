"""MySQL-specific DDL guardrails for MCP tables."""
from __future__ import annotations

import importlib.util
from pathlib import Path

import sqlalchemy as sa
from sqlalchemy.dialects import mysql
from sqlalchemy.schema import CreateColumn, CreateTable

import app.models  # noqa: F401 - register related foreign-key tables
from app.models.mcp import McpServer


def _load_migration():
    path = (
        Path(__file__).resolve().parents[1]
        / "alembic"
        / "versions"
        / "0052_mcp_servers.py"
    )
    spec = importlib.util.spec_from_file_location("migration_0052_mcp_servers", path)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_mcp_model_mysql_text_columns_have_no_literal_defaults():
    ddl = str(CreateTable(McpServer.__table__).compile(dialect=mysql.dialect()))
    for line in ddl.splitlines():
        if "headers_encrypted" in line or "allowed_tools" in line:
            assert "DEFAULT" not in line.upper()


def test_mcp_migration_mysql_text_columns_have_no_literal_defaults(monkeypatch):
    migration = _load_migration()
    created: list[tuple[str, tuple[sa.Column, ...]]] = []

    class Inspector:
        @staticmethod
        def has_table(_name: str) -> bool:
            return False

    monkeypatch.setattr(migration.sa, "inspect", lambda _bind: Inspector())
    monkeypatch.setattr(migration.op, "get_bind", lambda: object())
    monkeypatch.setattr(
        migration.op,
        "create_table",
        lambda name, *columns: created.append((name, columns)),
    )
    monkeypatch.setattr(migration.op, "create_index", lambda *_args, **_kwargs: None)
    monkeypatch.setattr(migration, "_extend_permissions", lambda: None)

    migration.upgrade()

    text_columns = [
        column
        for _name, columns in created
        for column in columns
        if isinstance(column.type, sa.Text)
    ]
    assert text_columns
    for column in text_columns:
        ddl = str(CreateColumn(column).compile(dialect=mysql.dialect()))
        assert "DEFAULT" not in ddl.upper()
