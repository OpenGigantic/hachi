"""MCP server health probing over live JSON-RPC connections."""

from __future__ import annotations

import time
from dataclasses import dataclass
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Mapping

    from hachi.core.mcp._client import MCPServerConnection

_JSONRPC_METHOD_NOT_FOUND = -32601


@dataclass(frozen=True, slots=True)
class MCPHealthStatus:
    """Health snapshot for a single MCP server connection."""

    name: str
    healthy: bool
    latency_ms: float
    transport: str
    tool_count: int
    error: str | None = None


def _evaluate_ping_response(response: dict[str, object] | None) -> tuple[bool, str | None]:
    """Interpret a JSON-RPC ``ping`` response as ``(healthy, error)``."""
    if response is None:
        return False, "ping timed out or returned no response"
    if "error" in response:
        err = response["error"]
        if isinstance(err, dict) and err.get("code") == _JSONRPC_METHOD_NOT_FOUND:
            # Server answered JSON-RPC but does not implement ping; it is reachable.
            return True, None
        detail = err.get("message", err) if isinstance(err, dict) else err
        return False, str(detail)
    return True, None


def ping_server(server: MCPServerConnection) -> MCPHealthStatus:
    """Probe one live MCP server connection using JSON-RPC ``ping``.

    Args:
        server: An :class:`MCPServerConnection` managed by :class:`MCPManager`.

    Returns:
        An :class:`MCPHealthStatus` recording reachability, latency, and any error.
    """
    tool_count = len(server.tools)

    if not server.is_alive:
        return MCPHealthStatus(
            name=server.name,
            healthy=False,
            latency_ms=0.0,
            transport=server.transport_kind,
            tool_count=tool_count,
            error=server._last_error or "server not connected",
        )

    started = time.monotonic()
    try:
        response = server._send_request("ping", {})
    except (OSError, RuntimeError, TimeoutError, ValueError) as exc:
        elapsed_ms = round((time.monotonic() - started) * 1000.0, 2)
        return MCPHealthStatus(
            name=server.name,
            healthy=False,
            latency_ms=elapsed_ms,
            transport=server.transport_kind,
            tool_count=tool_count,
            error=str(exc),
        )

    elapsed_ms = round((time.monotonic() - started) * 1000.0, 2)
    healthy, error = _evaluate_ping_response(response)
    return MCPHealthStatus(
        name=server.name,
        healthy=healthy,
        latency_ms=elapsed_ms,
        transport=server.transport_kind,
        tool_count=tool_count,
        error=error,
    )


def check_servers_health(
    servers: Mapping[str, MCPServerConnection],
) -> list[MCPHealthStatus]:
    """Probe every server in *servers* sorted by name."""
    return [ping_server(servers[name]) for name in sorted(servers)]
