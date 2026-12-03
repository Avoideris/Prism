from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, Field


class QueryResult(BaseModel):
    dbms: str
    status: Literal["ok", "error", "timeout", "expected_error"]
    columns: list[str] = Field(default_factory=list)
    rows: list[list[Any]] = Field(default_factory=list)
    duration_ms: float | None = None
    rowcount: int | None = None
    truncated: bool = False
    error: str | None = None
    error_code: str | None = None
    sqlstate: str | None = None


class CellDiff(BaseModel):
    dbms: str
    baseline: str
    kind: str
    row: int | None = None
    column: str | None = None
    expected: Any = None
    actual: Any = None
    statement_index: int | None = None
    line: int | None = None


class OperationReport(BaseModel):
    operation: Literal["status", "exec", "mtr", "bench"]
    results: dict[str, Any]
    diffs: list[CellDiff] = Field(default_factory=list)
    chart_data: dict[str, Any] = Field(default_factory=dict)
    report_html: str | None = None