"""SSRF validation and IP pinning helpers for remote MCP SSE/HTTP transports (BB-367)."""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING, Any

from hachi.core.config import read_env
from hachi.core.errors import MCPError
from hachi.core.security import ValidationResult, pin_url_candidates, validate_outbound_url

if TYPE_CHECKING:
    from collections.abc import Mapping
    from contextlib import AbstractContextManager

    import httpx

logger = logging.getLogger(__name__)


def mcp_allow_private() -> bool:
    """Return True when ``HACHI_REST_ALLOW_PRIVATE`` opts in to private-network MCP hosts."""
    return read_env("HACHI_REST_ALLOW_PRIVATE", "false").strip().lower() in {
        "1",
        "true",
        "yes",
    }


def validate_mcp_url(url: str) -> ValidationResult:
    """Validate a remote MCP ``sse``/``http`` endpoint URL with loopback allowed."""
    return validate_outbound_url(
        url,
        allow_private=mcp_allow_private(),
        allow_loopback=True,
    )


def build_pinned_http_client(
    url: str,
    *,
    headers: Mapping[str, str],
    timeout: float,
) -> httpx.Client | None:
    """Validate *url* and return a no-redirect ``httpx.Client``, or ``None`` if blocked."""
    import httpx

    net_result = validate_mcp_url(url)
    if not net_result.ok:
        logger.warning("[mcp/http] URL blocked by SSRF guard: %s", net_result.reason)
        return None
    return httpx.Client(headers=dict(headers), timeout=timeout, follow_redirects=False)


def open_pinned_sse_stream(
    client: httpx.Client,
    base_url: str,
    base_headers: Mapping[str, str] | None = None,
) -> tuple[AbstractContextManager[httpx.Response], httpx.Response]:
    """Validate and open a pinned-IP SSE stream for *base_url* (trying ``/sse`` first).

    Returns:
        The open stream, which the caller exits to close it, and the response to read.
    """
    for candidate_url in (f"{base_url}/sse", base_url):
        net_result = validate_mcp_url(candidate_url)
        if not net_result.ok:
            raise MCPError(f"MCP SSE URL blocked by SSRF guard: {net_result.reason}")
        candidates = pin_url_candidates(candidate_url, net_result, base_headers)
        for connect_url, headers, extensions in candidates:
            try:
                stream = client.stream(
                    "GET",
                    connect_url,
                    headers=headers,
                    extensions=extensions,
                )
                response = stream.__enter__()
                if response.status_code == 200:
                    return stream, response
                stream.__exit__(None, None, None)
            except Exception as exc:
                logger.debug("[mcp/sse] candidate %s failed: %s", connect_url, exc)
    raise MCPError(f"Failed to open SSE stream for {base_url}")


def post_pinned_mcp(
    client: httpx.Client,
    url: str,
    message: dict[str, Any],
    *,
    extra_headers: Mapping[str, str] | None = None,
    timeout: float = 30.0,
) -> httpx.Response:
    """Validate *url* and POST *message* to a pinned IP without following redirects."""
    import httpx

    net_result = validate_mcp_url(url)
    if not net_result.ok:
        raise MCPError(f"MCP endpoint URL blocked by SSRF guard: {net_result.reason}")

    candidates = pin_url_candidates(url, net_result, extra_headers)
    last_exc: httpx.ConnectError | httpx.ConnectTimeout | None = None
    for connect_url, headers, extensions in candidates:
        try:
            return client.post(
                connect_url,
                json=message,
                headers=headers or None,
                extensions=extensions,
                timeout=timeout,
            )
        except (httpx.ConnectError, httpx.ConnectTimeout) as exc:
            last_exc = exc
    if last_exc is not None:
        raise last_exc
    raise MCPError(f"No validated IP candidates for MCP endpoint {url}")
