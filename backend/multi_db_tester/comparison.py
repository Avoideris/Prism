from __future__ import annotations

from datetime import date, datetime, time
from decimal import Decimal, InvalidOperation
from typing import Any

from .models import CellDiff, QueryResult


def normalize_value(value: Any) -> Any:
    if value is None or isinstance(value, bool):
        return value
    if isinstance(value, (int, float, Decimal)):
        try:
            return Decimal(str(value)).quantize(Decimal("0.000000001"))
        except (InvalidOperation, ValueError):
            return str(value)
    if isinstance(value, (datetime, date, time)):
        return value.isoformat()
    if isinstance(value, (bytes, bytearray, memoryview)):
        return bytes(value)
    return value


def compare_results(baseline: QueryResult, target: QueryResult, *,
                    statement_index: int | None = None, line: int | None = None) -> list[CellDiff]:
    def diff(kind: str, **kwargs: Any) -> CellDiff:
        return CellDiff(dbms=target.dbms, baseline=baseline.dbms, kind=kind,
                        statement_index=statement_index, line=line, **kwargs)

    if baseline.status != target.status or baseline.status not in {"ok", "expected_error"}:
        return [diff("status", expected=baseline.status, actual=target.status)]
    if baseline.status == "expected_error":
        return [] if baseline.error_code == target.error_code else [diff(
            "error_code", expected=baseline.error_code, actual=target.error_code)]
    if baseline.truncated or target.truncated:
        return [diff("truncated", expected=baseline.truncated, actual=target.truncated)]
    if len(set(baseline.columns)) != len(baseline.columns) or len(set(target.columns)) != len(target.columns):
        return [diff("duplicate_columns", expected=baseline.columns, actual=target.columns)]
    if set(baseline.columns) != set(target.columns):
        return [diff("columns", expected=baseline.columns, actual=target.columns)]
    differences: list[CellDiff] = []
    if len(baseline.rows) != len(target.rows):
        differences.append(diff("row_count", expected=len(baseline.rows), actual=len(target.rows)))
    target_columns = {name: index for index, name in enumerate(target.columns)}
    for row_index in range(min(len(baseline.rows), len(target.rows))):
        left, right = baseline.rows[row_index], target.rows[row_index]
        if len(left) != len(baseline.columns) or len(right) != len(target.columns):
            differences.append(diff("row_width", row=row_index, expected=len(left), actual=len(right)))
            continue
        for column_index, name in enumerate(baseline.columns):
            expected = left[column_index]
            actual = right[target_columns[name]]
            if normalize_value(expected) != normalize_value(actual):
                differences.append(diff("cell", row=row_index, column=name,
                                        expected=expected, actual=actual))
    return differences