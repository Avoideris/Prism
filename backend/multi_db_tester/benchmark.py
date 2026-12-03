from __future__ import annotations

from statistics import mean
from typing import Any

from pydantic import BaseModel, Field

from .config import DBMSConfig
from .connections import create_db_engine, execute_on_connection


class BenchQuery(BaseModel):
    name: str = Field(min_length=1)
    sql: str = Field(min_length=1)


class BenchConfig(BaseModel):
    setup: list[str] = Field(default_factory=list, max_length=100)
    queries: list[BenchQuery] = Field(min_length=1, max_length=100)
    teardown: list[str] = Field(default_factory=list, max_length=100)
    iterations: int = Field(default=10, ge=1, le=1000)
    warmup: int = Field(default=0, ge=0, le=100)


def summarize_samples(samples: list[float]) -> dict[str, float | int]:
    if not samples:
        raise ValueError("No successful benchmark iterations")
    ordered = sorted(samples)

    def percentile(p: float) -> float:
        rank = (len(ordered) - 1) * p
        lower = int(rank)
        return ordered[lower] + (ordered[min(lower + 1, len(ordered) - 1)] - ordered[lower]) * (rank - lower)

    return {
        "count": len(ordered), "min_ms": round(ordered[0], 4),
        "max_ms": round(ordered[-1], 4), "mean_ms": round(mean(ordered), 4),
        "p50_ms": round(percentile(0.50), 4), "p95_ms": round(percentile(0.95), 4),
        "p99_ms": round(percentile(0.99), 4),
    }


def run_bench_target(config: DBMSConfig, payload: dict) -> dict[str, Any]:
    bench = BenchConfig.model_validate(payload["bench"])
    engine = create_db_engine(config, payload.get("connect_timeout", 5))
    output: dict[str, Any] = {"queries": {}, "setup_errors": [], "teardown_errors": []}
    try:
        with engine.connect() as conn:
            try:
                for sql in bench.setup:
                    result = execute_on_connection(conn, sql, config.name, max_rows=1)
                    if result.status == "error":
                        conn.rollback()
                        raise RuntimeError("Benchmark setup failed: " + (result.error or "unknown error"))
                    conn.commit()
                for query in bench.queries:
                    samples: list[float] = []
                    errors: list[str] = []
                    for index in range(bench.warmup + bench.iterations):
                        result = execute_on_connection(conn, query.sql, config.name,
                                                       payload.get("max_rows", 1000))
                        if result.status == "error":
                            conn.rollback()
                            errors.append(result.error or "Query failed")
                        else:
                            conn.commit()
                            if index >= bench.warmup:
                                samples.append(result.duration_ms or 0)
                    output["queries"][query.name] = {
                        "samples_ms": samples, "errors": errors,
                        "stats": summarize_samples(samples) if samples else None,
                    }
            finally:
                for sql in bench.teardown:
                    result = execute_on_connection(conn, sql, config.name, max_rows=1)
                    if result.status == "error":
                        conn.rollback()
                        output["teardown_errors"].append(result.error)
                    else:
                        conn.commit()
        return output
    finally:
        engine.dispose()