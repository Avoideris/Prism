from __future__ import annotations

from dataclasses import dataclass
import re
from typing import Any

from .config import DBMSConfig
from .connections import create_db_engine, execute_on_connection
from .models import QueryResult
from .mtr_parser.nodes import MtrCommandType as Kind
from .mtr_parser.parser import COMMAND_MAP, MtrParser


class UnsupportedDirective(ValueError):
    pass


@dataclass(frozen=True)
class TestStep:
    line: int
    sql: str
    expected_error: str | None = None
    sorted_result: bool = False
    replace_pairs: tuple[tuple[str, str], ...] = ()


def parse_test(text: str) -> list[TestStep]:
    if len(text) > 1_000_000:
        raise ValueError("MTR input exceeds 1 MB")
    for line_no, line in enumerate(text.splitlines(), 1):
        match = re.match(r"\s*--\s*([A-Za-z_]\w*)\b", line)
        if match and match.group(1).lower() not in COMMAND_MAP:
            raise UnsupportedDirective(f"unsupported_directive: {match.group(1)} at line {line_no}")
    commands = MtrParser("<text>").parse_text(text).commands
    pending_error: str | None = None
    sorted_result = False
    replacements: tuple[tuple[str, str], ...] = ()
    steps: list[TestStep] = []
    for command in commands:
        kind = command.cmd_type
        if kind == Kind.ERROR:
            pending_error = ",".join(spec.raw for spec in command.error_specs)
        elif kind == Kind.SORTED_RESULT:
            sorted_result = True
        elif kind == Kind.REPLACE_RESULT:
            replacements = tuple((spec.from_str, spec.to_str) for spec in command.replace_results)
        elif kind == Kind.DELIMITER:
            continue  # Parser has already consumed the delimiter for subsequent SQL.
        elif kind in (Kind.SQL, Kind.QUERY):
            steps.append(TestStep(line=command.line_no, sql=command.argument.strip().rstrip(";"),
                                  expected_error=pending_error, sorted_result=sorted_result,
                                  replace_pairs=replacements))
            pending_error = None
            sorted_result = False
            replacements = ()
        else:
            raise UnsupportedDirective(f"unsupported_directive: {kind.name.lower()} at line {command.line_no}")
    if pending_error or sorted_result or replacements:
        raise ValueError("MTR directive must be followed by a SQL statement")
    if not steps:
        raise ValueError("MTR file contains no SQL statements")
    return steps


def _apply_replace(result: QueryResult, pairs: tuple[tuple[str, str], ...]) -> None:
    if not pairs:
        return
    result.rows = [[_replace(value, pairs) for value in row] for row in result.rows]


def _replace(value: Any, pairs: tuple[tuple[str, str], ...]) -> Any:
    text = str(value) if value is not None else "NULL"
    for old, new in pairs:
        text = text.replace(old, new)
    return text


def run_mtr_target(config: DBMSConfig, payload: dict) -> dict:
    steps = [TestStep(**step) for step in payload["steps"]]
    engine = create_db_engine(config, payload.get("connect_timeout", 5))
    try:
        with engine.connect() as conn:
            output: list[str] = []
            results: list[dict] = []
            for step in steps:
                result = execute_on_connection(conn, step.sql, config.name, payload.get("max_rows", 1000))
                if result.status == "error":
                    conn.rollback()
                    expected = (step.expected_error or "").split(",")
                    if step.expected_error and (result.error_code in expected or
                                                f"S{result.sqlstate}" in expected):
                        result.status = "expected_error"
                elif step.expected_error:
                    conn.rollback()
                    result.status = "error"
                    result.error = f"Expected error {step.expected_error}, but SQL succeeded"
                else:
                    conn.commit()
                _apply_replace(result, step.replace_pairs)
                if step.sorted_result:
                    result.rows.sort(key=lambda row: tuple(str(value) for value in row))
                output.append(step.sql + ";")
                if result.status == "ok" and result.columns:
                    output.append("\t".join(result.columns))
                    output.extend("\t".join("NULL" if value is None else str(value) for value in row)
                                  for row in result.rows)
                elif result.status in {"error", "expected_error"}:
                    output.append(f"ERROR: ({result.error_code or result.sqlstate or '?'})")
                results.append(result.model_dump(mode="python"))
            return {"statements": results, "output": "\n".join(output)}
    finally:
        engine.dispose()