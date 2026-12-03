from pathlib import Path

from alembic import command
from alembic.config import Config
from sqlalchemy import create_engine, inspect, text

from app.config import settings


def test_0050_adds_named_folder_fk_to_legacy_sqlite(tmp_path, monkeypatch):
    db_path = tmp_path / "legacy-0049.db"
    engine = create_engine(f"sqlite+pysqlite:///{db_path}", future=True)
    try:
        with engine.begin() as conn:
            conn.execute(text("CREATE TABLE projects (id INTEGER PRIMARY KEY)"))
            conn.execute(text("INSERT INTO projects (id) VALUES (1)"))
            conn.execute(text("CREATE TABLE test_cases (id INTEGER PRIMARY KEY, project_id INTEGER, name VARCHAR(255))"))
            conn.execute(text("INSERT INTO test_cases (id, project_id, name) VALUES (7, 1, 'legacy case')"))
            conn.execute(text("CREATE TABLE ai_test_case_drafts (published_case_id INTEGER, module_name VARCHAR(128))"))
            conn.execute(text("CREATE TABLE alembic_version (version_num VARCHAR(32) NOT NULL)"))
            conn.execute(text("INSERT INTO alembic_version (version_num) VALUES ('0049_ai_test_roles_sliders')"))
    finally:
        engine.dispose()

    monkeypatch.setattr(settings, "DATABASE_URL", f"sqlite+aiosqlite:///{db_path.as_posix()}")
    cfg = Config()
    cfg.set_main_option("script_location", str(Path(__file__).resolve().parents[1] / "alembic"))
    cfg.set_main_option("sqlalchemy.url", f"sqlite+pysqlite:///{db_path.as_posix()}")
    command.upgrade(cfg, "0050_case_folders")

    engine = create_engine(f"sqlite+pysqlite:///{db_path}", future=True)
    try:
        insp = inspect(engine)
        assert "folder_id" in {col["name"] for col in insp.get_columns("test_cases")}
        foreign_keys = insp.get_foreign_keys("test_cases")
        folder_fk = next(fk for fk in foreign_keys if fk["constrained_columns"] == ["folder_id"])
        assert folder_fk["name"] == "fk_test_cases_folder_id_case_folders"
        with engine.connect() as conn:
            assert conn.execute(text("SELECT id, name FROM test_cases WHERE id=7")).one() == (7, "legacy case")
            assert conn.execute(text("SELECT version_num FROM alembic_version")).scalar_one() == "0050_case_folders"
    finally:
        engine.dispose()
