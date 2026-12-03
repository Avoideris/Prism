"""Embeddable cross-database SQL testing and benchmarking API."""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Literal

import sqlparse

from .benchmark import BenchConfig, run_bench_target
from .comparison import compare_results
from .config import DBMSConfig, load_configs
from .connections import check_status, run_sql
from .models import CellDiff, OperationReport, QueryResult
from .mtr import parse_test, run_mtr_target
from .report import render_report
from .workers import run_targets

__all__ = ["DBMSConfig", "MultiDBTester", "load_configs"]


class MultiDBTester:
    def __init__(self, configs: list[DBMSConfig], *, timeout_seconds: float = 30):
        if len({config.name for config in configs}) != len(configs):
            raise ValueError("DBMS names must be unique")
        if not 0 < timeout_seconds <= 3600:
            raise ValueError("timeout_seconds must be between 0 and 3600")
        self.configs = {config.name: config for config in configs if config.enabled}
        self.timeout_seconds = timeout_seconds

    def _targets(self, names: list[str] | None) -> list[DBMSConfig]:
        if names is None:
            names = list(self.configs)
        if not names or len(names) != len(set(names)):
            raise ValueError("Select one or more distinct DBMS targets")
        missing = set(names) - self.configs.keys()
        if missing:
            raise ValueError(f"Unknown or disabled DBMS targets: {', '.join(sorted(missing))}")
        return [self.configs[name] for name in names]

    @staticmethod
    def _output(report: OperationReport, json_output: bool) -> OperationReport | dict:
        return report.model_dump(mode="json") if json_output else report

    def status(self, dbms_list: list[str] | None = None, *, json_output: bool = False) -> OperationReport | dict:
        targets = self._targets(dbms_list)
        results = run_targets(targets, check_status, {"connect_timeout": min(5, self.timeout_seconds)},
                              timeout_seconds=self.timeout_seconds)
        return self._output(OperationReport(operation="status", results=results), json_output)

    def exec_sql(self, sql: str | Path, dbms_list: list[str], *,
                 json_output: bool = False) -> OperationReport | dict:
        targets = self._targets(dbms_list)
        content = sql.read_text(encoding="utf-8") if isinstance(sql, Path) else sql
        if not isinstance(content, str) or not content.strip() or len(content) > 1_000_000:
            raise ValueError("SQL must contain 1 to 1,000,000 characters")
        statements = [statement.strip() for statement in sqlparse.split(content) if statement.strip()]
        if len(statements) > 100:
            raise ValueError("At most 100 SQL statements are supported")
        results = run_targets(targets, run_sql, {"statements": statements,
                              "connect_timeout": min(5, self.timeout_seconds)},
                              timeout_seconds=self.timeout_seconds)
        report = OperationReport(operation="exec", results=results,
                                 diffs=self._compare_statements(targets, results))
        report.report_html = render_report(report)
        return self._output(report, json_output)

    @staticmethod
    def _compare_statements(targets: list[DBMSConfig], results: dict[str, dict],
                            lines: list[int] | None = None) -> list[CellDiff]:
        baseline = targets[0].name
        first = results[baseline]
        diffs: list[CellDiff] = []
        for target in targets[1:]:
            other = results[target.name]
            if first["status"] != "ok" or other["status"] != "ok":
                diffs.append(CellDiff(dbms=target.name, baseline=baseline, kind="status",
                                      expected=first["status"], actual=other["status"]))
                continue
            left = first["data"]["statements"]
            right = other["data"]["statements"]
            for index in range(max(len(left), len(right))):
                if index >= len(left) or index >= len(right):
                    diffs.append(CellDiff(dbms=target.name, baseline=baseline, kind="statement_count",
                                          statement_index=index + 1, expected=len(left), actual=len(right)))
                    continue
                diffs.extend(compare_results(QueryResult.model_validate(left[index]),
                                             QueryResult.model_validate(right[index]),
                                             statement_index=index + 1,
                                             line=lines[index] if lines else None))
        return diffs

    def run_mtr(self, test_file: str | Path, dbms_list: list[str], *,
                expected_content: str | None = None,
                json_output: bool = False) -> OperationReport | dict:
        targets = self._targets(dbms_list)
        content = test_file.read_text(encoding="utf-8") if isinstance(test_file, Path) else test_file
        steps = parse_test(content)
        results = run_targets(targets, run_mtr_target, {
            "steps": [step.__dict__ for step in steps],
            "connect_timeout": min(5, self.timeout_seconds),
        }, timeout_seconds=self.timeout_seconds)
        diffs = self._compare_statements(targets, results, [step.line for step in steps])
        if expected_content is not None:
            for target in targets:
                entry = results[target.name]
                if entry["status"] == "ok":
                    actual = entry["data"]["output"].strip()
                    if actual != expected_content.strip():
                        diffs.append(CellDiff(dbms=target.name, baseline="expected.result",
                                              kind="expected_result", expected=expected_content.strip(),
                                              actual=actual))
        report = OperationReport(operation="mtr", results=results, diffs=diffs)
        report.report_html = render_report(report)
        return self._output(report, json_output)

    def run_bench(self, bench_config: dict | str | Path, dbms_list: list[str], *,
                  json_output: bool = False) -> OperationReport | dict:
        targets = self._targets(dbms_list)
        if isinstance(bench_config, Path):
            bench_config = json.loads(bench_config.read_text(encoding="utf-8"))
        elif isinstance(bench_config, str):
            bench_config = json.loads(bench_config)
        bench = BenchConfig.model_validate(bench_config)
        results = run_targets(targets, run_bench_target, {
            "bench": bench.model_dump(), "connect_timeout": min(5, self.timeout_seconds),
        }, timeout_seconds=self.timeout_seconds)
        charts: dict[str, dict[str, dict[str, float]]] = {}
        for name, entry in results.items():
            if entry["status"] != "ok":
                continue
            for query, details in entry["data"]["queries"].items():
                stats = details["stats"]
                if stats:
                    charts.setdefault(query, {})[name] = {"p95_ms": stats["p95_ms"]}
        for entries in charts.values():
            maximum = max(entry["p95_ms"] for entry in entries.values()) or 1
            for entry in entries.values():
                entry["bar_percent"] = round(100 * entry["p95_ms"] / maximum, 2)
        report = OperationReport(operation="bench", results=results, chart_data=charts)
        report.report_html = render_report(report)
        return self._output(report, json_output)