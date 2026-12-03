# Multi-DB SQL Tester

Embeddable cross-database SQL execution, mysqltest-style consistency checks, and performance benchmarks. Supports Python 3.10+, MySQL/PyMySQL, PostgreSQL/psycopg2 and MySQL-protocol TDSQL, TiDB and OceanBase. An SQLite adapter is available for local tests. No REPL or external report assets are used.

## Files

- `config.py` defines `DBMSConfig` and loads named targets from JSON or environment variables.
- `connections.py` creates bounded SQLAlchemy Core connection pools and executes SQL.
- `workers.py` launches one isolated process per target and terminates workers on timeout.
- `mtr.py` converts mysqltest commands to SQL steps and rejects unsupported directives.
- `mtr_parser/` vendors the MIT-licensed parser from `sjyango/rosetta` commit `a322df9103ec1d33d2b5e7c4a906f0267e4c6f66` (see `LICENSE`).
- `comparison.py` matches column names regardless of order and normalizes numeric values.
- `benchmark.py` collects warmup-free samples, percentiles and chart data.
- `report.py` and `templates/report.html` generate a standalone escaped HTML report with inline CSS.
- `api.py` exposes the standalone FastAPI app and reusable router; `__init__.py` exports the library API.

## Installation and configuration

From `backend/`, install `pip install -r multi_db_tester/requirements.txt`. Production Prism uses its existing `backend/requirements.txt` and Docker image. Give the target credentials only through environment variables or an administrator-owned JSON file, never in a request body:

```json
{"databases":[
  {"name":"mysql-main","driver":"mysql","host":"db.example","port":3306,"user":"tester","password_env":"MYSQL_TEST_PASSWORD","database":"tests"},
  {"name":"pg-main","driver":"postgresql","host":"pg.example","port":5432,"user":"tester","password_env":"PG_TEST_PASSWORD","database":"tests"}
]}
```

Set `MULTIDB_CONFIG_PATH` to the JSON file, or set `MULTIDB_CONFIG_JSON` to the entire JSON object. `MULTIDB_CONFIG_JSON` takes precedence. A JSON record may also contain a `password` field for environments with a secret-managed file. Supported drivers: `mysql`, `pymysql`, `postgres`, `postgresql`, `psycopg2`, `tdsql`, `tidb`, `oceanbase`, `sqlite`; the three MySQL-compatible extensions use the PyMySQL dialect. All target names must be unique.

Inside Prism, if neither configuration variable is set, the new API uses the platform's existing encrypted database connection records. Targets are named `<project_id>:<connection_id>:<name>` (or `global:<connection_id>:<name>`). Requests require the existing `db:manage` permission; the route prefix is `/api/v1/sql-test`.

## Python library

```python
from pathlib import Path
from multi_db_tester import DBMSConfig, MultiDBTester, load_configs

tester = MultiDBTester(load_configs(), timeout_seconds=30)
print(tester.status(json_output=True))
report = tester.exec_sql(Path("queries.sql"), ["mysql-main", "pg-main"])
print(report.diffs)
mtr = tester.run_mtr(Path("case.test"), ["mysql-main", "pg-main"],
                     expected_content=Path("case.result").read_text(encoding="utf-8"))
bench = tester.run_bench(Path("bench.json"), ["mysql-main", "pg-main"])
Path("/opt/Prism/ai/tmp/example-report.html").write_text(bench.report_html, encoding="utf-8")
```

For each method, `json_output=True` returns a JSON-compatible dictionary instead of a Pydantic `OperationReport`. `exec_sql` and `run_mtr` accept inline text or a `Path`; `run_bench` accepts a dictionary, JSON text, or a `Path`. Reports also contain raw per-target results and the MTR difference list or benchmark chart data.

## HTTP service

For an independent service set `MULTIDB_API_KEY` and the target configuration, then run from `backend/`:

```bash
uvicorn multi_db_tester.api:create_app --factory --host 127.0.0.1 --port 8099
```

Send `X-MultiDB-Key: <key>` on all standalone requests. The existing Prism route instead uses the platform session and `db:manage`. Examples (all requests are JSON):

```json
POST /exec
{"sql":"SELECT 1 AS n","dbms_list":["mysql-main","pg-main"],"options":{"timeout_seconds":30,"json_output":true}}

POST /mtr
{"file_content":"SELECT 1 AS n;\n","expected_content":"SELECT 1 AS n;\nn\n1","dbms_list":["mysql-main","pg-main"]}

POST /bench
{"bench_config":{"setup":[],"queries":[{"name":"probe","sql":"SELECT 1"}],"iterations":10,"warmup":2,"teardown":[]},"dbms_list":["mysql-main","pg-main"]}

POST /status
{"dbms_list":["mysql-main","pg-main"]}
```

`/exec` also accepts `file_content` instead of `sql`; `/bench` also accepts JSON `file_content` instead of `bench_config`. The Prism HTTP prefix is `/api/v1/sql-test` rather than the standalone root. HTTP responses always use the structured JSON model; `report_html` can be saved as a standalone HTML file by the caller. No request can provide an arbitrary server-side file path or database credentials.

## MTR compatibility and limits

Parser syntax comes from rosetta/mysqltest. Executable directives are SQL, `--query`, `--error`, `--sorted_result`, `--replace_result`, and `--delimiter`. Other directives, including `--source`, shell execution, file operations, variables and conditional blocks, fail *before* connecting with `unsupported_directive`; they are never silently skipped. The optional expected `.result` text uses one SQL line followed by a tab-separated column-name line and its row lines. Without an expected file, results from each target are compared against the first requested DBMS. Numeric values are compared within 1e-9; row order matters unless `--sorted_result` is used. Duplicate column names or truncated results are reported as indeterminate differences.

Each target runs in a separately spawned process. A timeout or connection failure for one target appears in that target's result and does not wait for another. Processes and their per-target connection pools are disposed after each operation. The configured timeout covers the *entire target operation* including warmup and benchmark iterations. Execution responses cap each SQL result set at 1,000 rows; truncation is indicated rather than claiming equality. Use test databases and database accounts with the minimum required privileges for SQL that modifies data.

Run the focused tests with `python -m pytest -p no:cacheprovider tests/test_multi_db_tester.py -q`.