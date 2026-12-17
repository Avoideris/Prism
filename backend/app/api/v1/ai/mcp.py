"""MCP server management and connection probes."""
from __future__ import annotations

import json
from datetime import datetime, timezone

from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.v1.auth import require_permission
from app.core.exceptions import BadRequestError, NotFoundError
from app.database import get_db
from app.models.mcp import McpServer
from app.models.system import User
from app.services.mcp_credentials import header_names, store_headers
from app.services.mcp_runtime import (
    McpError,
    invalidate_tool_cache,
    list_server_tools,
    validate_server_url,
)

router = APIRouter(prefix="/mcp")


class McpServerIn(BaseModel):
    name: str = Field(min_length=1, max_length=128)
    transport: str = "streamable_http"
    url: str = Field(min_length=1, max_length=1024)
    headers: dict[str, str] | None = None
    enabled: bool = True
    allow_private: bool = False
    verify_tls: bool = True
    timeout_seconds: int = Field(default=30, ge=1, le=120)
    allowed_tools: list[str] = Field(default_factory=list)


class McpServerUpdate(McpServerIn):
    headers: dict[str, str] | None = None
    keep_headers: bool = True


def _parse_json_list(value: str | None) -> list:
    try:
        parsed = json.loads(value or "[]")
    except ValueError:
        return []
    return parsed if isinstance(parsed, list) else []


def _server_view(row: McpServer) -> dict:
    tools = _parse_json_list(row.last_tools)
    return {
        "id": row.id,
        "name": row.name,
        "transport": row.transport,
        "url": row.url,
        "enabled": bool(row.enabled),
        "allow_private": bool(row.allow_private),
        "verify_tls": bool(row.verify_tls),
        "timeout_seconds": row.timeout_seconds,
        "allowed_tools": _parse_json_list(row.allowed_tools),
        "header_names": header_names(row.headers_encrypted),
        "has_headers": bool(header_names(row.headers_encrypted)),
        "last_tools": tools,
        "tool_count": len(tools),
        "last_error": row.last_error,
        "last_checked_at": row.last_checked_at,
        "created_by": row.created_by,
        "created_at": row.created_at,
        "updated_at": row.updated_at,
    }


async def _get_server(db: AsyncSession, server_id: int) -> McpServer:
    row = await db.get(McpServer, server_id)
    if row is None:
        raise NotFoundError("MCP 服务不存在")
    return row


@router.get("/available")
async def available_mcp_servers(
    _: User = Depends(require_permission("mcp:use", aliases=("mcp:manage",))),
    db: AsyncSession = Depends(get_db),
):
    rows = (
        await db.execute(
            select(McpServer)
            .where(McpServer.enabled == 1)
            .order_by(McpServer.name.asc(), McpServer.id.asc())
        )
    ).scalars().all()
    return {
        "code": 200,
        "message": "success",
        "data": [
            {
                "id": row.id,
                "name": row.name,
                "transport": row.transport,
                "tool_count": len(_parse_json_list(row.last_tools)),
                "last_error": row.last_error,
                "last_checked_at": row.last_checked_at,
            }
            for row in rows
        ],
    }


@router.get("/servers")
async def list_mcp_servers(
    _: User = Depends(require_permission("mcp:manage")),
    db: AsyncSession = Depends(get_db),
):
    rows = (
        await db.execute(select(McpServer).order_by(McpServer.id.asc()))
    ).scalars().all()
    return {"code": 200, "message": "success", "data": [_server_view(row) for row in rows]}


def _apply_server_input(row: McpServer, data: McpServerIn, *, replace_headers: bool) -> None:
    row.name = data.name.strip()
    row.transport = data.transport.strip()
    row.url = data.url.strip()
    row.enabled = int(data.enabled)
    row.allow_private = int(data.allow_private)
    row.verify_tls = int(data.verify_tls)
    row.timeout_seconds = data.timeout_seconds
    row.allowed_tools = json.dumps(
        list(dict.fromkeys(item.strip() for item in data.allowed_tools if item.strip())),
        ensure_ascii=False,
    )
    if replace_headers:
        try:
            row.headers_encrypted = store_headers(data.headers)
        except ValueError as exc:
            raise BadRequestError(str(exc)) from exc


@router.post("/servers")
async def create_mcp_server(
    data: McpServerIn,
    current: User = Depends(require_permission("mcp:manage")),
    db: AsyncSession = Depends(get_db),
):
    row = McpServer(created_by=current.id)
    _apply_server_input(row, data, replace_headers=True)
    try:
        await validate_server_url(row)
    except McpError as exc:
        raise BadRequestError(str(exc)) from exc
    db.add(row)
    await db.commit()
    await db.refresh(row)
    return {"code": 200, "message": "MCP 服务已创建", "data": _server_view(row)}


@router.put("/servers/{server_id}")
async def update_mcp_server(
    server_id: int,
    data: McpServerUpdate,
    _: User = Depends(require_permission("mcp:manage")),
    db: AsyncSession = Depends(get_db),
):
    row = await _get_server(db, server_id)
    _apply_server_input(row, data, replace_headers=not data.keep_headers)
    try:
        await validate_server_url(row)
    except McpError as exc:
        raise BadRequestError(str(exc)) from exc
    row.last_error = None
    row.last_tools = None
    row.last_checked_at = None
    await invalidate_tool_cache(row.id)
    await db.commit()
    await db.refresh(row)
    return {"code": 200, "message": "MCP 服务已更新", "data": _server_view(row)}


@router.delete("/servers/{server_id}")
async def delete_mcp_server(
    server_id: int,
    _: User = Depends(require_permission("mcp:manage")),
    db: AsyncSession = Depends(get_db),
):
    row = await _get_server(db, server_id)
    await invalidate_tool_cache(row.id)
    await db.delete(row)
    await db.commit()
    return {"code": 200, "message": "MCP 服务已删除", "data": {"id": server_id}}


@router.post("/servers/{server_id}/probe")
async def probe_mcp_server(
    server_id: int,
    _: User = Depends(require_permission("mcp:manage")),
    db: AsyncSession = Depends(get_db),
):
    row = await _get_server(db, server_id)
    try:
        tools = await list_server_tools(row, refresh=True)
        row.last_tools = json.dumps(tools, ensure_ascii=False)
        row.last_error = None
        message = f"连接成功，发现 {len(tools)} 个工具"
    except Exception as exc:  # noqa: BLE001
        tools = []
        row.last_tools = None
        row.last_error = f"{type(exc).__name__}: {exc}"[:2000]
        message = row.last_error
    row.last_checked_at = datetime.now(timezone.utc)
    await db.commit()
    await db.refresh(row)
    if row.last_error:
        raise BadRequestError(message)
    return {"code": 200, "message": message, "data": _server_view(row)}
