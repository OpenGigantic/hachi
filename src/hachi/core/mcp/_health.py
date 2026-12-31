"""MCP server health probing over live JSON-RPC connections."""

from __future__ import annotations

import time
from dataclasses import dataclass
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Mapping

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


def _evaluate_ping_response(response: object) -> tuple[bool, str | None]:
    """Interpret a JSON-RPC ``ping`` response as ``(healthy, error)``."""
    if response is None:
        return False, "ping timed out or returned no response"
    if isinstance(response, dict) and "error" in response:
        err = response["error"]
        if isinstance(err, dict) and err.get("code") == _JSONRPC_METHOD_NOT_FOUND:
            # Server answered JSON-RPC but does not implement ping; it is reachable.
            return True, None
        detail = err.get("message", err) if isinstance(err, dict) else err
        return False, str(detail)
    return True, None


def ping_server(server: object) -> MCPHealthStatus:
    """Probe one live MCP server connection using JSON-RPC ``ping``.

    Args:
        server: An ``MCPServerConnection`` instance managed by :class:`MCPManager`.

    Returns:
        An :class:`MCPHealthStatus` recording reachability, latency, and any error.
    """
    name = str(getattr(server, "name", "unknown"))
    transport = str(getattr(server, "transport_kind", "unknown"))
    raw_tools = getattr(server, "tools", ())
    tool_count = len(raw_tools) if isinstance(raw_tools, (list, tuple)) else 0

    if not bool(getattr(server, "is_alive", False)):
        last_error = getattr(server, "_last_error", None)
        return MCPHealthStatus(
            name=name,
            healthy=False,
            latency_ms=0.0,
            transport=transport,
            tool_count=tool_count,
            error=str(last_error) if last_error else "server not connected",
        )

    send_fn = getattr(server, "_send_request", None)
    if not callable(send_fn):
        return MCPHealthStatus(
            name=name,
            healthy=False,
            latency_ms=0.0,
            transport=transport,
            tool_count=tool_count,
            error="transport does not expose JSON-RPC request dispatch",
        )

    started = time.monotonic()
    try:
        response = send_fn("ping", {})
    except (OSError, RuntimeError, TimeoutError, ValueError) as exc:
        elapsed_ms = round((time.monotonic() - started) * 1000.0, 2)
        return MCPHealthStatus(
            name=name,
            healthy=False,
            latency_ms=elapsed_ms,
            transport=transport,
            tool_count=tool_count,
            error=str(exc),
        )

    elapsed_ms = round((time.monotonic() - started) * 1000.0, 2)
    healthy, error = _evaluate_ping_response(response)
    return MCPHealthStatus(
        name=name,
        healthy=healthy,
        latency_ms=elapsed_ms,
        transport=transport,
        tool_count=tool_count,
        error=error,
    )


def check_servers_health(servers: Mapping[str, object]) -> list[MCPHealthStatus]:
    """Probe every server in *servers* sorted by name."""
    return [ping_server(servers[name]) for name in sorted(servers)]
