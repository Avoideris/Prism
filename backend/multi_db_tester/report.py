from __future__ import annotations

from pathlib import Path

from jinja2 import Environment, FileSystemLoader, select_autoescape

from .models import OperationReport


def render_report(report: OperationReport) -> str:
    env = Environment(
        loader=FileSystemLoader(Path(__file__).parent / "templates"),
        autoescape=select_autoescape(["html"]),
    )
    return env.get_template("report.html").render(
        operation=report.operation, results=report.results,
        diffs=report.diffs, chart_data=report.chart_data,
    )