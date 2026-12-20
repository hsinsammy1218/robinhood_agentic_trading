"""Pluggable transport for Robinhood MCP tool calls.

The default HTTP transport talks to ``https://agent.robinhood.com/mcp/trading``. Cursor injects
auth when the MCP server is enabled in the IDE; a standalone runner must supply
``ROBINHOOD_MCP_AUTHORIZATION`` (e.g. ``Bearer <token>``).
"""

from __future__ import annotations

import json
from typing import Any, Callable, Protocol


class McpTransportError(RuntimeError):
    """Raised when an MCP tool call fails or returns an unexpected shape."""


class McpTransport(Protocol):
    def call_tool(self, name: str, arguments: dict[str, Any]) -> dict[str, Any]:
        """Invoke an MCP tool and return its ``data`` payload dict."""


def extract_tool_data(result: Any) -> dict[str, Any]:
    """Normalize MCP tool results to the ``data`` object."""

    if isinstance(result, dict):
        if "data" in result:
            data = result["data"]
            return data if isinstance(data, dict) else {}
        return result

    content = getattr(result, "content", None)
    if content:
        for block in content:
            text = getattr(block, "text", None)
            if not text:
                continue
            try:
                parsed = json.loads(text)
            except json.JSONDecodeError:
                continue
            if isinstance(parsed, dict):
                data = parsed.get("data", parsed)
                return data if isinstance(data, dict) else {}
    raise McpTransportError(f"Unexpected MCP tool response: {result!r}")


class CallableMcpTransport:
    """In-memory transport for tests."""

    def __init__(self, handler: Callable[[str, dict[str, Any]], dict[str, Any]]) -> None:
        self._handler = handler
        self.calls: list[tuple[str, dict[str, Any]]] = []

    def call_tool(self, name: str, arguments: dict[str, Any]) -> dict[str, Any]:
        self.calls.append((name, arguments))
        return self._handler(name, arguments)


class HttpMcpTransport:
    """Streamable-HTTP MCP client for the Robinhood trading server."""

    def __init__(self, url: str, *, headers: dict[str, str] | None = None) -> None:
        self._url = url.rstrip("/")
        self._headers = headers or {}

    def call_tool(self, name: str, arguments: dict[str, Any]) -> dict[str, Any]:
        import asyncio

        if name == "place_equity_order":
            raise McpTransportError("Real order transport disabled in dry-run build")
        return asyncio.run(self._call_tool_async(name, arguments))

    async def _call_tool_async(self, name: str, arguments: dict[str, Any]) -> dict[str, Any]:
        try:
            from mcp import ClientSession
            from mcp.client.streamable_http import create_mcp_http_client, streamable_http_client
        except ImportError as exc:
            raise McpTransportError(
                "The 'mcp' package is required for HTTP MCP transport. "
                "Install with: pip install mcp httpx"
            ) from exc

        async with (
            create_mcp_http_client(headers=self._headers) as client,
            streamable_http_client(self._url, http_client=client) as (read_stream, write_stream),
        ):
            async with ClientSession(read_stream, write_stream) as session:
                await session.initialize()
                result = await session.call_tool(name, arguments)
                if getattr(result, "isError", False):
                    raise McpTransportError(f"MCP tool {name!r} failed: {result!r}")
                return extract_tool_data(result)
