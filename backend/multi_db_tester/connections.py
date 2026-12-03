from __future__ import annotations

from datetime import date, datetime, time
from decimal import Decimal
from time import perf_counter
from typing import Any

from sqlalchemy import create_engine
from sqlalchemy.engine import Engine

from .config import DBMSConfig
from .models import QueryResult


def create_db_engine(config: DBMSConfig, connect_timeout: float = 5) -> Engine:
    url = config.sqlalchemy_url()
    if url.get_backend_name() == "sqlite":
        return create_engine(url, pool_pre_ping=True)
    return create_engine(
        url, pool_size=1, max_overflow=0, pool_pre_ping=True, pool_recycle=300,
        connect_args={"connect_timeout": max(1, int(connect_timeout))},
    )


def json_value(value: Any) -> Any:
    if isinstance(value, Decimal):
        return value
    if isinstance(value, (datetime, date, time)):
        return value.isoformat()
    if isinstance(value, (bytes, bytearray, memoryview)):
        return bytes(value).hex()
    if isinstance(value, (list, tuple)):
        return [json_value(item) for item in value]
    if isinstance(value, dict):
        return {str(key): json_value(item) for key, item in value.items()}
    return value


def error_info(exc: Exception) -> tuple[str | None, str | None]:
    original = getattr(exc, "orig", exc)
    args = getattr(original, "args", ())
    code = str(args[0]) if args and isinstance(args[0], int) else None
    state = getattr(original, "pgcode", None) or getattr(original, "sqlstate", None)
    return code, state


def execute_on_connection(conn: Any, sql: str, dbms: str, max_rows: int = 1000) -> QueryResult:
    start = perf_counter()
    try:
        result = conn.exec_driver_sql(sql)
        columns = list(result.keys()) if result.returns_rows else []
        rows: list[list[Any]] = []
        truncated = False
        if result.returns_rows:
            fetched = result.fetchmany(max_rows + 1)
            truncated = len(fetched) > max_rows
            rows = [[json_value(value) for value in row] for row in fetched[:max_rows]]
        return QueryResult(dbms=dbms, status="ok", columns=columns, rows=rows,
                           rowcount=result.rowcount if not result.returns_rows else len(rows),
                           truncated=truncated,
                           duration_ms=round((perf_counter() - start) * 1000, 4))
    except Exception as exc:
        code, state = error_info(exc)
        return QueryResult(dbms=dbms, status="error", error=str(exc), error_code=code,
                           sqlstate=state, duration_ms=round((perf_counter() - start) * 1000, 4))


def run_sql(config: DBMSConfig, payload: dict) -> dict:
    engine = create_db_engine(config, payload.get("connect_timeout", 5))
    try:
        with engine.connect() as conn:
            results: list[dict] = []
            for sql in payload["statements"]:
                result = execute_on_connection(conn, sql, config.name, payload.get("max_rows", 1000))
                if result.status == "error":
                    conn.rollback()
                else:
                    conn.commit()
                results.append(result.model_dump(mode="python"))
            return {"statements": results}
    finally:
        engine.dispose()


def check_status(config: DBMSConfig, payload: dict) -> dict:
    engine = create_db_engine(config, payload.get("connect_timeout", 5))
    try:
        with engine.connect() as conn:
            sql = "SELECT sqlite_version()" if config.driver == "sqlite" else "SELECT VERSION()"
            result = execute_on_connection(conn, sql, config.name, max_rows=1)
            if result.status != "ok":
                raise RuntimeError(result.error or "Version query failed")
            return {"reachable": True, "version": str(result.rows[0][0]),
                    "driver": config.driver, "database": config.database}
    finally:
        engine.dispose()