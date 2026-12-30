"""JSON-RPC ``ping`` health checks for active MCP server connections."""

from __future__ import annotations

import time
from dataclasses import dataclass
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Mapping


@dataclass(frozen=True, slots=True)
class MCPHealthStatus:
    """Health check result for a single MCP server connection.

    Attributes:
        server: Configured MCP server name.
        healthy: True when the server responded cleanly to JSON-RPC ``ping``.
        latency_ms: Round-trip ping latency in milliseconds.
        error: Human-readable reason when ``healthy`` is False; empty otherwise.
    """

    server: str
    healthy: bool
    latency_ms: float
    error: str = ""


def ping_server(name: str, server: object) -> MCPHealthStatus:
    """Probe one MCP server via JSON-RPC ``ping`` and return its health status.

    Never raises; transport and connection failures are captured in ``error``.

    Args:
        name: Configured server name.
        server: Active ``MCPServerConnection`` (or test double with ``ping`` or
            ``_send_request``).

    Returns:
        :class:`MCPHealthStatus` with ``healthy``, ``latency_ms``, and ``error``.
    """
    start = time.monotonic()
    ping_fn = getattr(server, "ping", None)
    send_fn = getattr(server, "_send_request", None)
    if not callable(ping_fn) and not callable(send_fn):
        return MCPHealthStatus(
            server=name,
            healthy=False,
            latency_ms=0.0,
            error="server transport does not support ping",
        )
    try:
        if callable(ping_fn):
            response = ping_fn()
        elif callable(send_fn):
            response = send_fn("ping", {})
        else:
            response = None
        elapsed_ms = round((time.monotonic() - start) * 1000.0, 2)
        if response is None:
            return MCPHealthStatus(
                server=name,
                healthy=False,
                latency_ms=elapsed_ms,
                error="empty response to ping",
            )
        return MCPHealthStatus(server=name, healthy=True, latency_ms=elapsed_ms)
    except Exception as exc:  # noqa: BLE001 (health probe boundary catches transport errors)
        elapsed_ms = round((time.monotonic() - start) * 1000.0, 2)
        return MCPHealthStatus(
            server=name,
            healthy=False,
            latency_ms=elapsed_ms,
            error=str(exc) or type(exc).__name__,
        )


def check_servers_health(servers: Mapping[str, object]) -> list[MCPHealthStatus]:
    """Ping every server in *servers* in sorted-name order and return their statuses."""
    return [ping_server(name, servers[name]) for name in sorted(servers)]
