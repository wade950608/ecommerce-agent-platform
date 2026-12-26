"""MCP Client adapter supporting Streamable HTTP (Docker/prod) and in-memory MCPServer (tests)."""

from __future__ import annotations

import asyncio
import json
import os
from collections.abc import Generator
from typing import Any

from dotenv import load_dotenv
from mcp import Client
from mcp.client.streamable_http import httpx2
from mcp.server.mcpserver import MCPServer

load_dotenv()


class _StaticBearerAuth(httpx2.Auth):
    def __init__(self, token: str) -> None:
        self._header = f"Bearer {token}"

    def auth_flow(
        self, request: httpx2.Request
    ) -> Generator[httpx2.Request, httpx2.Response, None]:
        request.headers["Authorization"] = self._header
        yield request


class MCPOrdersClient:
    """Connects to the self-built mcp-orders server and exposes OpenAI-format tool schemas."""

    def __init__(
        self,
        url: str | None = None,
        token: str | None = None,
        in_memory_server: MCPServer | None = None,
        prefix: str = "mcp__",
    ) -> None:
        self.url = url or os.getenv("MCP_ORDERS_URL", "http://127.0.0.1:8001/mcp")
        self.token = token if token is not None else os.getenv("MCP_TOKEN", "")
        self.in_memory_server = in_memory_server
        self.prefix = prefix
        self._cached_schemas: list[dict[str, Any]] | None = None

    def _build_client(self) -> Client:
        if self.in_memory_server is not None:
            return Client(self.in_memory_server)
        auth = _StaticBearerAuth(self.token) if self.token else None
        return Client(self.url, auth=auth)

    async def alist_tool_schemas(self, refresh: bool = False) -> list[dict[str, Any]]:
        if self._cached_schemas is not None and not refresh:
            return self._cached_schemas
        async with self._build_client() as client:
            result = await client.list_tools()
        schemas: list[dict[str, Any]] = []
        for tool in result.tools:
            schema = (
                getattr(tool, "input_schema", None)
                or getattr(tool, "inputSchema", None)
                or {"type": "object", "properties": {}}
            )
            schemas.append(
                {
                    "type": "function",
                    "function": {
                        "name": f"{self.prefix}{tool.name}",
                        "description": tool.description or tool.name,
                        "parameters": schema,
                    },
                }
            )
        self._cached_schemas = schemas
        return schemas

    async def acall_tool(self, prefixed_name: str, arguments: dict[str, Any]) -> str:
        raw_name = (
            prefixed_name[len(self.prefix) :]
            if prefixed_name.startswith(self.prefix)
            else prefixed_name
        )
        async with self._build_client() as client:
            result = await client.call_tool(raw_name, arguments)
        structured = getattr(result, "structured_content", None)
        if structured is None:
            structured = getattr(result, "structuredContent", None)
        is_err = bool(getattr(result, "is_error", getattr(result, "isError", False)))
        if structured is not None and not is_err:
            return json.dumps(structured, ensure_ascii=False)
        parts: list[str] = []
        for item in result.content:
            text = getattr(item, "text", None)
            parts.append(text if text is not None else str(item))
        joined = "\n".join(parts).strip()
        if is_err:
            return json.dumps({"error": joined or "MCP tool execution failed"}, ensure_ascii=False)
        return joined or "{}"

    def list_tool_schemas(self, refresh: bool = False) -> list[dict[str, Any]]:
        return asyncio.run(self.alist_tool_schemas(refresh=refresh))

    def call_tool(self, prefixed_name: str, arguments: dict[str, Any]) -> str:
        return asyncio.run(self.acall_tool(prefixed_name, arguments))
