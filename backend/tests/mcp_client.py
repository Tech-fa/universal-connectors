"""Use the MCP endpoint of a running test app with the official MCP client."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from typing import Any

import httpx2
from key_auth import KeyApi, bearer
from mcp import Client
from mcp.client.streamable_http import streamable_http_client
from mcp_types import CallToolResult

# "auto" speaks the newest revision. "legacy" starts with initialize, as older clients do.
MODES = ("auto", "legacy")


def with_client[T](
    api: KeyApi, headers: dict[str, str], work: Callable[[Client], Awaitable[T]], mode: Any = "auto"
) -> T:
    """Run ``work`` with a connected client, in the event loop that the app runs in."""

    async def run() -> T:
        transport = httpx2.ASGITransport(app=api.admin.app)
        async with httpx2.AsyncClient(transport=transport, headers=headers, timeout=20) as http:
            connection = streamable_http_client("http://testserver/mcp", http_client=http)
            async with Client(connection, mode=mode) as client:
                return await work(client)

    assert api.admin.portal is not None
    return api.admin.portal.call(run)


def call(api: KeyApi, key: dict[str, Any], tool: str, *, mode: Any = "auto", **arguments: Any) -> Any:
    """Call one tool and return its answer. An error raises an AssertionError."""

    result = call_result(api, key, tool, arguments, mode)
    assert not result.is_error, result.structured_content
    return result.structured_content


def call_result(
    api: KeyApi, key: dict[str, Any], tool: str, arguments: dict[str, Any], mode: Any = "auto"
) -> CallToolResult:
    async def work(client: Client) -> CallToolResult:
        return await client.call_tool(tool, arguments)

    return with_client(api, bearer(key), work, mode)


def refused(api: KeyApi, key: dict[str, Any], tool: str, **arguments: Any) -> dict[str, Any]:
    result = call_result(api, key, tool, arguments)
    assert result.is_error, result.structured_content
    error: dict[str, Any] = result.structured_content["error"]
    return error
