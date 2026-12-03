"""Focused contracts for the embeddable cross-database SQL module."""
from decimal import Decimal
import time

import pytest

from multi_db_tester import DBMSConfig
from multi_db_tester.benchmark import summarize_samples
from multi_db_tester.comparison import compare_results
from multi_db_tester.mtr import UnsupportedDirective, parse_test
from multi_db_tester.models import QueryResult
from multi_db_tester.workers import run_targets


def _fake_db(config: DBMSConfig, _: dict) -> dict:
    if config.name == "slow":
        time.sleep(20)
    return {"status": "ok", "columns": ["value"], "rows": [[1]]}


def _config(name: str) -> DBMSConfig:
    return DBMSConfig(name=name, driver="mysql", host="127.0.0.1", port=3306,
                      user="tester", password="secret", database="test")


def test_comparison_normalizes_numbers_and_column_order():
    baseline = QueryResult(dbms="mysql", status="ok", columns=["name", "amount"],
                           rows=[["Ada", Decimal("1.00")]], duration_ms=1)
    target = QueryResult(dbms="postgres", status="ok", columns=["amount", "name"],
                         rows=[[1.0, "Ada"]], duration_ms=2)
    assert compare_results(baseline, target) == []
    target.rows = [[2.0, "Ada"]]
    diffs = compare_results(baseline, target)
    assert len(diffs) == 1
    assert (diffs[0].dbms, diffs[0].row, diffs[0].column) == ("postgres", 0, "amount")


def test_mtr_parses_directives_and_rejects_shell_commands():
    steps = parse_test("--sorted_result\nSELECT 2 AS n UNION ALL SELECT 1 AS n;\n--error 1062\nINSERT INTO t VALUES (1);\n")
    assert [step.line for step in steps] == [2, 4]
    assert steps[0].sorted_result is True
    assert steps[1].expected_error == "1062"
    with pytest.raises(UnsupportedDirective, match="exec"):
        parse_test("--exec echo unsafe\n")


def test_parallel_worker_timeout_does_not_hold_other_database():
    start = time.monotonic()
    results = run_targets([_config("fast"), _config("slow")], _fake_db, {}, timeout_seconds=2)
    assert results["fast"]["status"] == "ok"
    assert results["slow"]["status"] == "timeout"
    assert time.monotonic() - start < 7


def test_benchmark_percentiles_exclude_warmup_and_interpolate():
    stats = summarize_samples([10, 20, 30, 40, 50])
    assert stats == {"count": 5, "min_ms": 10, "max_ms": 50, "mean_ms": 30,
                     "p50_ms": 30, "p95_ms": 48, "p99_ms": 49.6}

def test_sql_file_and_status_are_usable_as_library(tmp_path):
    from multi_db_tester import MultiDBTester
    from pathlib import Path
    config = DBMSConfig(name="local", driver="sqlite", database=str(tmp_path / "test.sqlite"))
    tester = MultiDBTester([config], timeout_seconds=8)
    script = tmp_path / "query.sql"
    script.write_text("SELECT 1 AS n; SELECT 2 AS n;", encoding="utf-8")
    result = tester.exec_sql(Path(script), ["local"], json_output=True)
    assert result["results"]["local"]["status"] == "ok"
    assert [item["rows"][0][0] for item in result["results"]["local"]["data"]["statements"]] == [1, 2]
    assert tester.status(["local"], json_output=True)["results"]["local"]["data"]["reachable"] is True


def test_mtr_report_is_self_contained_and_rejects_unsafe_script(tmp_path):
    from multi_db_tester import MultiDBTester
    config = DBMSConfig(name="local", driver="sqlite", database=str(tmp_path / "mtr.sqlite"))
    tester = MultiDBTester([config], timeout_seconds=8)
    result = tester.run_mtr("SELECT 1 AS n;\n", ["local"],
                            expected_content="SELECT 1 AS n;\nn\n1", json_output=True)
    assert result["diffs"] == []
    assert "<style>" in result["report_html"]
    assert "http://" not in result["report_html"]
    with pytest.raises(UnsupportedDirective, match="exec"):
        tester.run_mtr("--exec echo unsafe\nSELECT 1;", ["local"])


def test_benchmark_warmup_is_not_counted(tmp_path):
    from multi_db_tester import MultiDBTester
    config = DBMSConfig(name="local", driver="sqlite", database=str(tmp_path / "bench.sqlite"))
    report = MultiDBTester([config], timeout_seconds=8).run_bench(
        {"queries": [{"name": "probe", "sql": "SELECT 1"}], "iterations": 3, "warmup": 1},
        ["local"], json_output=True)
    detail = report["results"]["local"]["data"]["queries"]["probe"]
    assert len(detail["samples_ms"]) == detail["stats"]["count"] == 3
    assert report["chart_data"]["probe"]["local"]["bar_percent"] == 100

@pytest.mark.asyncio
async def test_http_api_enforces_key_and_accepts_inline_sql(tmp_path):
    from httpx import ASGITransport, AsyncClient
    from multi_db_tester.api import create_app

    config = DBMSConfig(name="local", driver="sqlite", database=str(tmp_path / "http.sqlite"))
    app = create_app(configs=[config], api_key="test-key")
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        denied = await client.post("/exec", json={"sql": "SELECT 1", "dbms_list": ["local"]})
        assert denied.status_code == 401
        response = await client.post("/exec", headers={"X-MultiDB-Key": "test-key"},
                                     json={"file_content": "SELECT 1 AS n;", "dbms_list": ["local"]})
        assert response.status_code == 200, response.text
        assert response.json()["results"]["local"]["data"]["statements"][0]["rows"] == [[1]]
        unsafe = await client.post("/mtr", headers={"X-MultiDB-Key": "test-key"},
                                   json={"file_content": "--exec echo nope\n", "dbms_list": ["local"]})
        assert unsafe.status_code == 400

def test_query_execution_keeps_decimal_until_cross_db_comparison(monkeypatch):
    from multi_db_tester.connections import run_sql

    class Result:
        returns_rows = True
        rowcount = 1

        def keys(self):
            return ["amount"]

        def fetchmany(self, count):
            return [(Decimal("1.00"),)]

    class Connection:
        def __enter__(self):
            return self

        def __exit__(self, *_):
            pass

        def exec_driver_sql(self, sql):
            return Result()

        def commit(self):
            pass

    class Engine:
        def connect(self):
            return Connection()

        def dispose(self):
            pass

    monkeypatch.setattr("multi_db_tester.connections.create_db_engine", lambda *_: Engine())
    rows = run_sql(_config("mysql"), {"statements": ["SELECT 1"]})["statements"][0]["rows"]
    assert rows == [[Decimal("1.00")]]
    assert isinstance(rows[0][0], Decimal)


def test_prism_sql_routes_require_database_permission():
    from app.main import app
    routes = [route for route in _effective_routes(app) if route.path == "/api/v1/sql-test/exec"]
    assert len(routes) == 1
    assert any(getattr(dependency.call, "required_permission", None) == "db:manage"
               for dependency in routes[0].dependant.dependencies)

@pytest.mark.asyncio
async def test_prism_uses_existing_database_connections(monkeypatch):
    from types import SimpleNamespace
    from unittest.mock import AsyncMock, Mock
    from app.main import get_prism_tester

    row = SimpleNamespace(id=12, project_id=3, name="primary", dialect="mysql",
                          host="db.local", port=3306, username="tester",
                          password="encrypted", database="test")
    db = SimpleNamespace(execute=AsyncMock(return_value=SimpleNamespace(
        scalars=lambda: SimpleNamespace(all=lambda: [row]))))
    monkeypatch.delenv("MULTIDB_CONFIG_JSON", raising=False)
    monkeypatch.delenv("MULTIDB_CONFIG_PATH", raising=False)
    monkeypatch.setattr("app.main.decrypt", Mock(return_value="secret"))
    tester = await get_prism_tester(db=db)
    assert list(tester.configs) == ["3:12:primary"]
    assert tester.configs["3:12:primary"].sqlalchemy_url().password == "secret"

def test_benchmark_timeout_is_an_overall_target_deadline(monkeypatch):
    from multi_db_tester import MultiDBTester
    seen = []

    def fake_targets(configs, operation, payload, *, timeout_seconds):
        seen.append(timeout_seconds)
        return {"mysql": {"status": "timeout", "error": "deadline"}}

    monkeypatch.setattr("multi_db_tester.run_targets", fake_targets)
    MultiDBTester([_config("mysql")], timeout_seconds=3).run_bench(
        {"queries": [{"name": "probe", "sql": "SELECT 1"}], "iterations": 100},
        ["mysql"])
    assert seen == [3]

def test_mtr_reports_per_cell_cross_database_diff(tmp_path):
    import sqlite3
    from multi_db_tester import MultiDBTester
    configs = []
    for name, value in (("source", 1), ("target", 2)):
        path = tmp_path / f"{name}.sqlite"
        with sqlite3.connect(path) as conn:
            conn.execute("CREATE TABLE t (n INTEGER)")
            conn.execute("INSERT INTO t VALUES (?)", (value,))
        configs.append(DBMSConfig(name=name, driver="sqlite", database=str(path)))
    report = MultiDBTester(configs, timeout_seconds=8).run_mtr(
        "SELECT n FROM t;\n", ["source", "target"], json_output=True)
    assert [(item["dbms"], item["line"], item["row"], item["column"])
            for item in report["diffs"]] == [("target", 1, 0, "n")]
    assert 'class="diff"' in report["report_html"]


def test_report_escapes_database_cells(tmp_path):
    from multi_db_tester import MultiDBTester
    config = DBMSConfig(name="local", driver="sqlite", database=str(tmp_path / "html.sqlite"))
    report = MultiDBTester([config], timeout_seconds=8).exec_sql(
        "SELECT '<script>alert(1)</script>' AS value", ["local"], json_output=True)
    assert "&lt;script&gt;alert(1)&lt;/script&gt;" in report["report_html"]
    assert "<script>alert(1)</script>" not in report["report_html"]

def test_benchmark_setup_failure_marks_target_error(tmp_path):
    from multi_db_tester import MultiDBTester
    config = DBMSConfig(name="local", driver="sqlite", database=str(tmp_path / "bad-setup.sqlite"))
    report = MultiDBTester([config], timeout_seconds=8).run_bench(
        {"setup": ["INSERT INTO missing_table VALUES (1)"],
         "queries": [{"name": "probe", "sql": "SELECT 1"}]}, ["local"])
    assert report.results["local"]["status"] == "error"
    assert "setup" in report.results["local"]["error"].lower()

@pytest.mark.asyncio
async def test_sql_format_api_preserves_comments_and_needs_no_database_config():
    from httpx import ASGITransport, AsyncClient
    from multi_db_tester.api import create_app

    app = create_app(configs=[], api_key="test-key")
    sql = "-- keep this comment\nselect id, name from users where id = 1;"
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        denied = await client.post("/format", json={"sql": sql})
        assert denied.status_code == 401
        response = await client.post("/format", headers={"X-MultiDB-Key": "test-key"},
                                     json={"sql": sql})
        assert response.status_code == 200, response.text
        formatted = response.json()["formatted_sql"]
        assert "-- keep this comment" in formatted
        assert "SELECT id," in formatted
        assert "name" in formatted
        assert "FROM users" in formatted
        assert "WHERE id = 1" in formatted
        assert "\n" in formatted
        empty = await client.post("/format", headers={"X-MultiDB-Key": "test-key"},
                                  json={"sql": ""})
        assert empty.status_code == 422

def _effective_routes(router):
    from types import SimpleNamespace
    router = getattr(router, "router", router)
    result = []
    for route in router.routes:
        if hasattr(route, "effective_route_contexts"):
            result.extend(
                SimpleNamespace(
                    path=context.path_format,
                    methods=context.methods,
                    dependant=context.dependant,
                    original_route=context.original_route,
                )
                for context in route.effective_route_contexts()
            )
        else:
            result.append(route)
    return result
