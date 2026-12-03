from __future__ import annotations

import hmac
import json
import os
from typing import Any

import sqlparse

from fastapi import APIRouter, Depends, FastAPI, Header, HTTPException
from fastapi.concurrency import run_in_threadpool
from pydantic import BaseModel, Field, field_validator, model_validator

from . import DBMSConfig, MultiDBTester, load_configs
from .models import OperationReport


class Options(BaseModel):
    timeout_seconds: float = Field(default=30, gt=0, le=3600)
    json_output: bool = True


class FormatRequest(BaseModel):
    sql: str = Field(min_length=1, max_length=1_000_000)

    @field_validator("sql")
    @classmethod
    def require_sql(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("SQL must not be blank")
        return value


class FormatResponse(BaseModel):
    formatted_sql: str


class StatusRequest(BaseModel):
    dbms_list: list[str] | None = None
    options: Options = Field(default_factory=Options)


class ExecRequest(BaseModel):
    sql: str | None = None
    file_content: str | None = None
    dbms_list: list[str] = Field(min_length=1, max_length=16)
    options: Options = Field(default_factory=Options)

    @model_validator(mode="after")
    def one_sql_source(self):
        if (self.sql is None) == (self.file_content is None):
            raise ValueError("Provide exactly one of sql or file_content")
        return self


class MtrRequest(BaseModel):
    file_content: str = Field(min_length=1, max_length=1_000_000)
    expected_content: str | None = None
    dbms_list: list[str] = Field(min_length=1, max_length=16)
    options: Options = Field(default_factory=Options)


class BenchRequest(BaseModel):
    bench_config: dict[str, Any] | None = None
    file_content: str | None = None
    dbms_list: list[str] = Field(min_length=1, max_length=16)
    options: Options = Field(default_factory=Options)

    @model_validator(mode="after")
    def one_benchmark_source(self):
        if (self.bench_config is None) == (self.file_content is None):
            raise ValueError("Provide exactly one of bench_config or file_content")
        return self


def get_tester() -> MultiDBTester:
    return MultiDBTester(load_configs())


def _selected(tester: MultiDBTester, options: Options) -> MultiDBTester:
    return MultiDBTester(list(tester.configs.values()), timeout_seconds=options.timeout_seconds)


async def _execute(operation, *args) -> OperationReport:
    try:
        return await run_in_threadpool(operation, *args)
    except (ValueError, TypeError) as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


router = APIRouter(tags=["Multi-DB SQL testing"])


@router.post("/format", response_model=FormatResponse)
def format_sql(request: FormatRequest) -> FormatResponse:
    return FormatResponse(formatted_sql=sqlparse.format(
        request.sql, reindent=True, keyword_case="upper", strip_comments=False,
    ).strip())


@router.post("/status", response_model=OperationReport)
async def status(request: StatusRequest, tester: MultiDBTester = Depends(get_tester)):
    return await _execute(_selected(tester, request.options).status, request.dbms_list)


@router.post("/exec", response_model=OperationReport)
async def exec_sql(request: ExecRequest, tester: MultiDBTester = Depends(get_tester)):
    return await _execute(_selected(tester, request.options).exec_sql,
                          request.sql if request.sql is not None else request.file_content, request.dbms_list)


@router.post("/mtr", response_model=OperationReport)
async def mtr(request: MtrRequest, tester: MultiDBTester = Depends(get_tester)):
    selected = _selected(tester, request.options)
    try:
        return await run_in_threadpool(selected.run_mtr, request.file_content, request.dbms_list,
                                       expected_content=request.expected_content)
    except (ValueError, TypeError) as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post("/bench", response_model=OperationReport)
async def bench(request: BenchRequest, tester: MultiDBTester = Depends(get_tester)):
    source = request.bench_config if request.bench_config is not None else request.file_content
    return await _execute(_selected(tester, request.options).run_bench, source, request.dbms_list)


def create_app(*, configs: list[DBMSConfig] | None = None, api_key: str | None = None) -> FastAPI:
    secret = api_key or os.getenv("MULTIDB_API_KEY")
    if not secret:
        raise ValueError("MULTIDB_API_KEY is required for the standalone HTTP service")

    async def require_key(x_multidb_key: str | None = Header(default=None)) -> None:
        if not x_multidb_key or not hmac.compare_digest(x_multidb_key, secret):
            raise HTTPException(status_code=401, detail="Invalid API key")

    app = FastAPI(title="Multi-DB SQL Tester")
    if configs is not None:
        app.dependency_overrides[get_tester] = lambda: MultiDBTester(configs)
    app.include_router(router, dependencies=[Depends(require_key)])
    return app