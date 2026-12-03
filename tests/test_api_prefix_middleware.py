"""Unit tests for ``ApiPrefixMiddleware`` (the ``/api`` shim used by ``hachi serve``).

The web UI calls ``/api/<route>``; the gateway's routes have no prefix. These tests pin the
two jobs of the middleware at the ASGI level, with no FastAPI app involved:

* strip ``/api`` before routing (and touch nothing else), and
* attach the bearer token only to same-origin, loopback-addressed ``/api/`` requests.
"""

from __future__ import annotations

import asyncio
from typing import Any

from hachi.gateway.middleware.api_prefix import (
    API_PREFIXED_SCOPE_KEY,
    ApiPrefixMiddleware,
    is_trusted_local_request,
)

_TOKEN = "unit-test-token"
_LOCAL_HOST = "127.0.0.1:8787"


def _headers(**fields: str) -> list[tuple[bytes, bytes]]:
    """Build ASGI headers; ``sec_fetch_site`` -> ``sec-fetch-site``."""
    return [(k.replace("_", "-").encode(), v.encode()) for k, v in fields.items()]


def _call(
    path: str,
    *,
    headers: list[tuple[bytes, bytes]] | None = None,
    token: str | None = None,
    raw_path: bytes | None = None,
    scope_type: str = "http",
) -> dict[str, Any]:
    """Run the middleware once and return the scope the wrapped app received."""
    seen: dict[str, Any] = {}

    async def inner(scope: dict[str, Any], receive: Any, send: Any) -> None:
        seen.update(scope)
        seen["_called"] = True

    scope: dict[str, Any] = {
        "type": scope_type,
        "path": path,
        "raw_path": raw_path if raw_path is not None else path.encode(),
        "headers": headers if headers is not None else _headers(host=_LOCAL_HOST),
    }
    mw = ApiPrefixMiddleware(inner, bearer_token=token)
    asyncio.run(mw(scope, None, None))  # type: ignore[arg-type]
    assert seen.get("_called"), "wrapped app was not called"
    return seen


def _auth(seen: dict[str, Any]) -> list[bytes]:
    return [v for k, v in seen["headers"] if k == b"authorization"]


# --- prefix handling -------------------------------------------------------------------


def test_api_prefix_is_stripped_before_routing() -> None:
    seen = _call("/api/sessions")
    assert seen["path"] == "/sessions"
    assert seen["raw_path"] == b"/sessions"
    assert seen[API_PREFIXED_SCOPE_KEY] is True


def test_nested_path_and_ids_survive() -> None:
    seen = _call("/api/sessions/abc-123/stream", raw_path=b"/api/sessions/abc-123/stream")
    assert seen["path"] == "/sessions/abc-123/stream"
    assert seen["raw_path"] == b"/sessions/abc-123/stream"


def test_unprefixed_paths_are_untouched() -> None:
    for path in ("/sessions", "/health", "/v1/chat/completions", "/apiary", "/apis/x", "/"):
        seen = _call(path)
        assert seen["path"] == path, path
        assert API_PREFIXED_SCOPE_KEY not in seen, path


def test_bare_api_and_trailing_slash_are_not_rewritten() -> None:
    """``/api`` and ``/api/`` name no route; leave them to the normal 404 path."""
    for path in ("/api", "/api/"):
        seen = _call(path)
        assert seen["path"] == path
        assert API_PREFIXED_SCOPE_KEY not in seen


def test_only_the_leading_prefix_is_removed() -> None:
    assert _call("/api/api/sessions")["path"] == "/api/sessions"


def test_percent_encoded_raw_path_is_dropped_not_left_inconsistent() -> None:
    seen = _call("/api/sessions", raw_path=b"/%61pi/sessions")
    assert seen["path"] == "/sessions"
    assert "raw_path" not in seen


def test_original_scope_is_not_mutated() -> None:
    original: dict[str, Any] = {
        "type": "http",
        "path": "/api/sessions",
        "raw_path": b"/api/sessions",
        "headers": _headers(host=_LOCAL_HOST),
    }
    snapshot = {k: (list(v) if isinstance(v, list) else v) for k, v in original.items()}

    async def inner(scope: dict[str, Any], receive: Any, send: Any) -> None:
        return None

    mw = ApiPrefixMiddleware(inner, bearer_token=_TOKEN)
    asyncio.run(mw(original, None, None))  # type: ignore[arg-type]
    assert original == snapshot


def test_non_http_scopes_pass_through() -> None:
    for scope_type in ("lifespan", "websocket"):
        seen = _call("/api/sessions", scope_type=scope_type, token=_TOKEN)
        assert seen["path"] == "/api/sessions"
        assert _auth(seen) == []


# --- token injection -------------------------------------------------------------------


def test_token_is_attached_to_same_origin_loopback_requests() -> None:
    headers = _headers(host=_LOCAL_HOST, sec_fetch_site="same-origin")
    seen = _call("/api/sessions", headers=headers, token=_TOKEN)
    assert _auth(seen) == [f"Bearer {_TOKEN}".encode()]


def test_token_is_attached_for_ipv6_and_localhost_hosts() -> None:
    for host in ("[::1]:8787", "localhost:8787", "localhost"):
        seen = _call("/api/sessions", headers=_headers(host=host), token=_TOKEN)
        assert _auth(seen) == [f"Bearer {_TOKEN}".encode()], host


def test_matching_origin_is_accepted() -> None:
    headers = _headers(host=_LOCAL_HOST, origin=f"http://{_LOCAL_HOST}")
    assert _auth(_call("/api/sessions", headers=headers, token=_TOKEN))


def test_no_token_configured_means_nothing_is_attached() -> None:
    seen = _call("/api/sessions", headers=_headers(host=_LOCAL_HOST), token=None)
    assert _auth(seen) == []
    assert seen["path"] == "/sessions"  # prefix still stripped


def test_caller_supplied_authorization_is_never_overridden() -> None:
    headers = _headers(host=_LOCAL_HOST, authorization="Bearer caller-token")
    seen = _call("/api/sessions", headers=headers, token=_TOKEN)
    assert _auth(seen) == [b"Bearer caller-token"]


def test_unprefixed_requests_never_get_a_token() -> None:
    """Plain API clients keep authenticating themselves; only ``/api/`` is a UI channel."""
    seen = _call("/sessions", headers=_headers(host=_LOCAL_HOST), token=_TOKEN)
    assert _auth(seen) == []


def test_cross_origin_requests_get_no_token() -> None:
    cases = (
        _headers(host=_LOCAL_HOST, origin="http://evil.example"),
        _headers(host=_LOCAL_HOST, origin="null"),
        _headers(host=_LOCAL_HOST, origin="http://127.0.0.1:5173"),  # other localhost port
        _headers(host=_LOCAL_HOST, sec_fetch_site="cross-site"),
        _headers(host=_LOCAL_HOST, sec_fetch_site="same-site"),
    )
    for headers in cases:
        seen = _call("/api/sessions", headers=headers, token=_TOKEN)
        assert _auth(seen) == [], headers
        assert seen["path"] == "/sessions"  # still routed; the gateway will answer 401


def test_non_loopback_host_header_gets_no_token() -> None:
    """DNS rebinding: a hostile name resolving to 127.0.0.1 must not receive the token."""
    for host in ("evil.example:8787", "192.168.1.5:8787", "", "127.0.0.1.evil.example"):
        seen = _call("/api/sessions", headers=_headers(host=host) if host else [], token=_TOKEN)
        assert _auth(seen) == [], host


def test_is_trusted_local_request_direct() -> None:
    assert is_trusted_local_request(_headers(host=_LOCAL_HOST)) is True
    assert is_trusted_local_request(_headers(host="evil.example")) is False
    assert is_trusted_local_request([]) is False
