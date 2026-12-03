"""LLM tool loop backed by configured MCP servers."""
from __future__ import annotations

import json
import time
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.v1.ai.llm_client import _call_llm_tool_round_failover
from app.database import async_session_maker
from app.models.ai import LLMConfig
from app.models.mcp import McpServer, McpToolCall
from app.services.mcp_runtime import (
    McpError,
    McpToolBinding,
    build_tool_bindings,
    call_server_tool,
)

_MAX_SERVERS = 8
_MAX_TOOLS = 128
_MAX_ROUNDS = 6
_MAX_CALLS = 12
_SENSITIVE_KEYS = {"authorization", "token", "password", "secret", "api_key", "cookie"}


def _redact(value: Any) -> Any:
    if isinstance(value, dict):
        return {
            str(key): "***" if str(key).lower() in _SENSITIVE_KEYS else _redact(item)
            for key, item in value.items()
        }
    if isinstance(value, list):
        return [_redact(item) for item in value]
    return value


async def _audit_tool_call(
    *,
    session_id: int,
    user_id: int,
    binding: McpToolBinding,
    call_id: str,
    arguments: dict,
    status: str,
    duration_ms: int,
    result_text: str = "",
    error: str = "",
) -> None:
    async with async_session_maker() as audit_db:
        audit_db.add(
            McpToolCall(
                session_id=session_id,
                user_id=user_id,
                server_id=binding.server_id,
                call_id=call_id[:128] or None,
                tool_name=binding.tool_name,
                status=status,
                arguments_json=json.dumps(_redact(arguments), ensure_ascii=False)[:20_000],
                result_preview=result_text[:2000] or None,
                error=error[:2000] or None,
                duration_ms=duration_ms,
            )
        )
        await audit_db.commit()


async def _selected_servers(db: AsyncSession, server_ids: list[int]) -> list[McpServer]:
    unique = list(dict.fromkeys(server_ids))
    if not unique:
        return []
    if len(unique) > _MAX_SERVERS:
        raise McpError(f"每轮最多选择 {_MAX_SERVERS} 个 MCP 服务")
    rows = (
        await db.execute(
            select(McpServer)
            .where(McpServer.id.in_(unique), McpServer.enabled == 1)
            .order_by(McpServer.id.asc())
        )
    ).scalars().all()
    found = {row.id for row in rows}
    missing = [server_id for server_id in unique if server_id not in found]
    if missing:
        raise McpError(f"MCP 服务不存在或已停用：{missing}")
    by_id = {row.id: row for row in rows}
    return [by_id[server_id] for server_id in unique]


async def run_mcp_agent(
    db: AsyncSession,
    cfg: LLMConfig | None,
    messages: list[dict],
    server_ids: list[int],
    *,
    session_id: int,
    user_id: int,
    diag: dict,
) -> tuple[str, LLMConfig | None]:
    servers = await _selected_servers(db, server_ids)
    bindings = await build_tool_bindings(servers)
    if not bindings:
        raise McpError("所选 MCP 服务没有可用工具，请先在配置页测试连接")
    if len(bindings) > _MAX_TOOLS:
        raise McpError(f"本轮 MCP 工具数超过 {_MAX_TOOLS}，请收窄允许工具列表")
    tools = [binding.as_openai_tool() for binding in bindings]
    by_alias = {binding.alias: binding for binding in bindings}
    server_by_id = {server.id: server for server in servers}
    conversation = list(messages)
    call_count = 0
    calls_diag: list[dict] = []
    diag["mcp_servers"] = [server.name for server in servers]
    diag["mcp_tool_count"] = len(bindings)
    diag["mcp_calls"] = calls_diag

    for _round in range(_MAX_ROUNDS):
        result = await _call_llm_tool_round_failover(db, cfg, conversation, tools, diag)
        if not result.tool_calls:
            return result.text, result.used_cfg
        conversation.append(result.assistant_message)
        for call in result.tool_calls:
            if call_count >= _MAX_CALLS:
                raise McpError(f"单轮 MCP 工具调用超过 {_MAX_CALLS} 次，已停止")
            call_count += 1
            function = call.get("function") or {}
            alias = str(function.get("name") or "")
            binding = by_alias.get(alias)
            if binding is None:
                raise McpError(f"模型请求了未知 MCP 工具：{alias}")
            try:
                arguments = json.loads(function.get("arguments") or "{}")
            except ValueError as exc:
                raise McpError(f"工具 {binding.tool_name} 参数不是有效 JSON") from exc
            if not isinstance(arguments, dict):
                raise McpError(f"工具 {binding.tool_name} 参数必须是对象")
            started = time.monotonic()
            status = "completed"
            error = ""
            try:
                text, is_error = await call_server_tool(
                    server_by_id[binding.server_id], binding.tool_name, arguments
                )
                if is_error:
                    status = "failed"
                    error = text
            except Exception as exc:  # noqa: BLE001
                status = "failed"
                error = f"{type(exc).__name__}: {exc}"
                text = error
                is_error = True
            duration_ms = round((time.monotonic() - started) * 1000)
            await _audit_tool_call(
                session_id=session_id,
                user_id=user_id,
                binding=binding,
                call_id=str(call.get("id") or ""),
                arguments=arguments,
                status=status,
                duration_ms=duration_ms,
                result_text=text,
                error=error,
            )
            calls_diag.append(
                {
                    "server": binding.server_name,
                    "tool": binding.tool_name,
                    "status": status,
                    "duration_ms": duration_ms,
                }
            )
            conversation.append(
                {
                    "role": "tool",
                    "tool_call_id": str(call.get("id") or ""),
                    "name": alias,
                    "content": text,
                    "is_error": is_error,
                }
            )
    raise McpError(f"MCP 工具调用达到最大轮数 {_MAX_ROUNDS}，未形成最终回答")
