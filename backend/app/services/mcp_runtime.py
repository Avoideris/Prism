"""Remote MCP Streamable HTTP client with SSRF, timeout and size guards."""
from __future__ import annotations

import asyncio
import hashlib
import ipaddress
import json
import re
import socket
import time
from dataclasses import dataclass
from urllib.parse import urlsplit

import httpx

from app.core.httpclient import trust_env_for
from app.models.mcp import McpServer
from app.services.mcp_credentials import read_headers

_PROTOCOL_VERSION = "2025-06-18"
_MAX_RESPONSE_BYTES = 2 * 1024 * 1024
_MAX_TOOL_TEXT = 200_000
_TOOL_CACHE_TTL = 60.0
_TOOL_NAME_RE = re.compile(r"[^A-Za-z0-9_-]+")
_tool_cache: dict[int, tuple[float, str, list[dict]]] = {}
_cache_lock = asyncio.Lock()


class McpError(RuntimeError):
    pass


@dataclass(frozen=True)
class McpToolBinding:
    alias: str
    server_id: int
    server_name: str
    tool_name: str
    description: str
    input_schema: dict

    def as_openai_tool(self) -> dict:
        return {
            "type": "function",
            "function": {
                "name": self.alias,
                "description": self.description or f"MCP tool {self.tool_name}",
                "parameters": self.input_schema or {"type": "object", "properties": {}},
            },
        }


def _config_signature(server: McpServer) -> str:
    raw = "|".join(
        [
            server.url,
            server.transport,
            str(server.verify_tls),
            str(server.allow_private),
            str(server.timeout_seconds),
            server.headers_encrypted or "",
            server.allowed_tools or "[]",
        ]
    )
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def _allowed_tool_names(server: McpServer) -> set[str] | None:
    try:
        parsed = json.loads(server.allowed_tools or "[]")
    except ValueError:
        parsed = []
    if not isinstance(parsed, list) or not parsed:
        return None
    return {str(item) for item in parsed if str(item).strip()}


async def validate_server_url(server: McpServer) -> str:
    if server.transport != "streamable_http":
        raise McpError("一期仅支持 Streamable HTTP 传输")
    parsed = urlsplit(server.url.strip())
    if parsed.scheme not in {"http", "https"} or not parsed.hostname:
        raise McpError("MCP 地址必须是完整的 http:// 或 https:// URL")
    if parsed.username or parsed.password:
        raise McpError("MCP 地址不能在 URL 中携带账号密码，请使用认证 Header")
    host = parsed.hostname.lower().rstrip(".")
    if (host == "localhost" or host.endswith(".localhost")) and not server.allow_private:
        raise McpError("MCP 地址指向本机；如确有需要，请显式允许内网地址")
    try:
        infos = await asyncio.get_running_loop().run_in_executor(
            None,
            lambda: socket.getaddrinfo(
                parsed.hostname,
                parsed.port or (443 if parsed.scheme == "https" else 80),
            ),
        )
    except OSError as exc:
        raise McpError(f"MCP 地址解析失败：{exc}") from exc
    addresses = {item[4][0].split("%", 1)[0] for item in infos}
    if not addresses:
        raise McpError("MCP 地址未解析到有效 IP")
    for raw in addresses:
        ip = ipaddress.ip_address(raw)
        if ip == ipaddress.ip_address("169.254.169.254"):
            raise McpError("禁止访问云主机元数据地址")
        unsafe = (
            ip.is_loopback
            or ip.is_link_local
            or ip.is_multicast
            or ip.is_unspecified
            or ip.is_reserved
            or ip.is_private
        )
        if unsafe and not server.allow_private:
            raise McpError("MCP 地址解析到内网或特殊地址，请由管理员显式允许")
    return server.url.strip()


def tool_alias(server_id: int, tool_name: str) -> str:
    safe = _TOOL_NAME_RE.sub("_", tool_name).strip("_") or "tool"
    digest = hashlib.sha1(tool_name.encode("utf-8")).hexdigest()[:8]
    return f"mcp_{server_id}_{safe[:35]}_{digest}"


def _decode_sse(text: str, request_id: int) -> dict:
    candidates: list[dict] = []
    data_lines: list[str] = []
    for line in text.splitlines() + [""]:
        if line.startswith("data:"):
            data_lines.append(line[5:].strip())
        elif not line and data_lines:
            raw = "\n".join(data_lines)
            data_lines = []
            try:
                payload = json.loads(raw)
            except ValueError:
                continue
            if isinstance(payload, dict):
                candidates.append(payload)
    for payload in candidates:
        if payload.get("id") == request_id:
            return payload
    if candidates:
        return candidates[-1]
    raise McpError("MCP 服务返回了空的 SSE 响应")


def _decode_rpc_response(response: httpx.Response, request_id: int) -> dict:
    raw = response.content
    if len(raw) > _MAX_RESPONSE_BYTES:
        raise McpError("MCP 响应超过 2MB 限制")
    if response.status_code >= 400:
        detail = raw.decode("utf-8", "replace")[:500]
        raise McpError(f"MCP HTTP {response.status_code}：{detail}")
    if not raw.strip():
        return {}
    content_type = response.headers.get("content-type", "").lower()
    text = raw.decode("utf-8", "replace")
    try:
        payload = (
            _decode_sse(text, request_id)
            if "text/event-stream" in content_type
            else json.loads(text)
        )
    except ValueError as exc:
        raise McpError(f"MCP 返回的不是有效 JSON：{text[:300]}") from exc
    if not isinstance(payload, dict):
        raise McpError("MCP 返回格式错误")
    if payload.get("error"):
        error = payload["error"]
        message = error.get("message") if isinstance(error, dict) else str(error)
        raise McpError(f"MCP 错误：{message}")
    if payload.get("id") not in (None, request_id):
        raise McpError("MCP 响应 ID 与请求不匹配")
    return payload


class _McpHttpSession:
    def __init__(self, server: McpServer, url: str) -> None:
        self.server = server
        self.url = url
        timeout = max(1, min(int(server.timeout_seconds or 30), 120))
        self.client = httpx.AsyncClient(
            timeout=httpx.Timeout(timeout),
            verify=bool(server.verify_tls),
            trust_env=trust_env_for(url),
            follow_redirects=False,
        )
        self.session_id: str | None = None
        self.next_id = 1

    async def __aenter__(self):
        await self.initialize()
        return self

    async def __aexit__(self, exc_type, exc, tb):
        if self.session_id:
            try:
                await self.client.delete(self.url, headers=self._headers())
            except Exception:
                pass
        await self.client.aclose()

    def _headers(self) -> dict[str, str]:
        headers = {
            "Accept": "application/json, text/event-stream",
            "Content-Type": "application/json",
            "MCP-Protocol-Version": _PROTOCOL_VERSION,
            **read_headers(self.server.headers_encrypted),
        }
        if self.session_id:
            headers["Mcp-Session-Id"] = self.session_id
        return headers

    async def _post(self, payload: dict, request_id: int) -> dict:
        response = await self.client.post(self.url, headers=self._headers(), json=payload)
        if response.headers.get("mcp-session-id"):
            self.session_id = response.headers["mcp-session-id"]
        return _decode_rpc_response(response, request_id)

    async def request(self, method: str, params: dict | None = None) -> dict:
        request_id = self.next_id
        self.next_id += 1
        payload = {"jsonrpc": "2.0", "id": request_id, "method": method}
        if params is not None:
            payload["params"] = params
        response = await self._post(payload, request_id)
        result = response.get("result", {})
        if not isinstance(result, dict):
            raise McpError("MCP result 格式错误")
        return result

    async def notify(self, method: str, params: dict | None = None) -> None:
        payload = {"jsonrpc": "2.0", "method": method}
        if params is not None:
            payload["params"] = params
        await self._post(payload, -1)

    async def initialize(self) -> None:
        result = await self.request(
            "initialize",
            {
                "protocolVersion": _PROTOCOL_VERSION,
                "capabilities": {},
                "clientInfo": {"name": "Prism", "version": "1.0"},
            },
        )
        selected = result.get("protocolVersion")
        if selected and not isinstance(selected, str):
            raise McpError("MCP 初始化返回了非法协议版本")
        await self.notify("notifications/initialized")


async def _fresh_session(server: McpServer) -> _McpHttpSession:
    url = await validate_server_url(server)
    return _McpHttpSession(server, url)


def _normalize_tools(server: McpServer, raw_tools: object) -> list[dict]:
    if not isinstance(raw_tools, list):
        raise McpError("MCP tools/list 返回格式错误")
    allowed = _allowed_tool_names(server)
    tools: list[dict] = []
    for raw in raw_tools:
        if not isinstance(raw, dict):
            continue
        name = str(raw.get("name") or "").strip()
        if not name or (allowed is not None and name not in allowed):
            continue
        schema = raw.get("inputSchema")
        if not isinstance(schema, dict):
            schema = {"type": "object", "properties": {}}
        tools.append(
            {
                "name": name,
                "description": str(raw.get("description") or "")[:4000],
                "inputSchema": schema,
            }
        )
    return tools


async def list_server_tools(server: McpServer, *, refresh: bool = False) -> list[dict]:
    signature = _config_signature(server)
    now = time.monotonic()
    async with _cache_lock:
        cached = _tool_cache.get(server.id)
        if not refresh and cached and cached[0] > now and cached[1] == signature:
            return cached[2]
    session = await _fresh_session(server)
    collected: list[dict] = []
    cursor: str | None = None
    async with session:
        for _ in range(20):
            result = await session.request("tools/list", {"cursor": cursor} if cursor else {})
            collected.extend(_normalize_tools(server, result.get("tools")))
            next_cursor = result.get("nextCursor")
            if not isinstance(next_cursor, str) or not next_cursor:
                break
            cursor = next_cursor
        else:
            raise McpError("MCP 工具分页超过 20 页，已停止")
    async with _cache_lock:
        _tool_cache[server.id] = (now + _TOOL_CACHE_TTL, signature, collected)
    return collected


async def build_tool_bindings(servers: list[McpServer]) -> list[McpToolBinding]:
    bindings: list[McpToolBinding] = []
    for server in servers:
        for tool in await list_server_tools(server):
            bindings.append(
                McpToolBinding(
                    alias=tool_alias(server.id, tool["name"]),
                    server_id=server.id,
                    server_name=server.name,
                    tool_name=tool["name"],
                    description=tool["description"],
                    input_schema=tool["inputSchema"],
                )
            )
    return bindings


def _tool_result_text(result: dict) -> tuple[str, bool]:
    blocks = result.get("content")
    parts: list[str] = []
    if isinstance(blocks, list):
        for block in blocks:
            if not isinstance(block, dict):
                continue
            if block.get("type") == "text":
                parts.append(str(block.get("text") or ""))
            elif block.get("type") in {"image", "audio", "resource", "resource_link"}:
                parts.append(f"[{block.get('type')} content omitted]")
    if result.get("structuredContent") is not None:
        parts.append(json.dumps(result["structuredContent"], ensure_ascii=False))
    text = "\n".join(part for part in parts if part).strip()
    if not text:
        text = json.dumps(result, ensure_ascii=False)
    if len(text) > _MAX_TOOL_TEXT:
        text = text[:_MAX_TOOL_TEXT] + "\n…（MCP 工具结果过长，已截断）"
    return text, bool(result.get("isError"))


async def call_server_tool(
    server: McpServer, tool_name: str, arguments: dict
) -> tuple[str, bool]:
    allowed = _allowed_tool_names(server)
    if allowed is not None and tool_name not in allowed:
        raise McpError(f"工具 {tool_name} 未在允许列表中")
    session = await _fresh_session(server)
    async with session:
        result = await session.request(
            "tools/call", {"name": tool_name, "arguments": arguments}
        )
    return _tool_result_text(result)


async def invalidate_tool_cache(server_id: int) -> None:
    async with _cache_lock:
        _tool_cache.pop(server_id, None)
