"""Same-origin ``/api`` shim for the bundled web UI served by ``hachi serve``.

Why this exists
---------------
The web UI always calls ``/api/<route>`` (``frontend/src/lib/data/client.ts``,
``API_BASE`` defaults to ``/api``), while the gateway's real routes have no prefix
(``/sessions``, ``/config``, ...). Every front door that normally sits in front of the
gateway strips that prefix:

* ``vite dev``  -> ``server.proxy['/api']`` rewrites ``/api/x`` to ``/x`` and injects the
  bearer token (``frontend/vite.config.ts``).
* Docker        -> nginx ``location /api/`` does the same (``frontend/nginx.conf.template``).

``hachi serve`` has no proxy: the gateway serves the SPA itself, on the same port, so
nothing stripped the prefix and every call returned 404 (and, once routed, 401 because the
browser holds no bearer token). This middleware plays the proxy's role in-process, and
only for the requests the UI makes through ``/api/``.

What it does
------------
1. ``/api/<rest>`` is rewritten to ``/<rest>`` before routing, so the UI reaches the real
   routes. Paths without the prefix are untouched, so every existing API client, route and
   OpenAPI path is unchanged. The scope is flagged (``API_PREFIXED_SCOPE_KEY``) so the SPA
   history fallback never answers a missing API route with ``index.html``.
2. When a ``bearer_token`` is supplied, it is attached to ``/api/`` requests that carry no
   ``Authorization`` header, exactly as the Vite/nginx proxies do, so the browser never has
   to hold the token. That is only done for requests that are demonstrably same-origin and
   addressed to a loopback ``Host`` (see :func:`is_trusted_local_request`); a page on another
   origin, or a DNS-rebinding attempt, gets no token and therefore the usual 401.

Pure ASGI on purpose: ``BaseHTTPMiddleware`` buffers streaming bodies and would break the
SSE stream at ``GET /sessions/{id}/stream`` (same constraint as ``TraceMiddleware``).
"""

from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:  # typing-only: keeps this module importable without starlette installed
    from starlette.types import ASGIApp, Receive, Scope, Send

#: Prefix the web UI puts in front of every gateway route.
API_PREFIX = "/api"

#: ASGI scope key set on every request that arrived through :data:`API_PREFIX`.
API_PREFIXED_SCOPE_KEY = "hachi.api_prefixed"

_LOOPBACK_NAMES = frozenset({"127.0.0.1", "localhost", "::1"})

#: ``Sec-Fetch-Site`` values that cannot come from a page on another origin. ``none`` is a
#: user-initiated navigation (typed URL / bookmark), never a script on a foreign page.
_SAME_ORIGIN_FETCH_SITES = frozenset({"same-origin", "none"})


def _first_header(headers: list[tuple[bytes, bytes]], name: bytes) -> str | None:
    """Return the first value of ``name`` (ASGI header names are lower-cased), or None."""
    for key, value in headers:
        if key == name:
            return value.decode("latin-1")
    return None


def _hostname(host_header: str) -> str:
    """Strip the port from a ``Host`` header value (handles ``[::1]:8787``)."""
    host = host_header.strip().lower()
    if host.startswith("["):
        return host[1:].split("]", 1)[0]
    return host.rsplit(":", 1)[0] if host.count(":") == 1 else host


def is_trusted_local_request(headers: list[tuple[bytes, bytes]]) -> bool:
    """Return True only for a same-origin request addressed to a loopback ``Host``.

    * ``Host`` must name a loopback address -> defeats DNS rebinding, where a hostile
      site resolves its own name to 127.0.0.1 and then talks to the gateway.
    * ``Sec-Fetch-Site`` (sent by every current browser), when present, must be
      ``same-origin`` (or ``none``) -> a request triggered by a page on another origin,
      even another localhost port (``same-site``), is refused.
    * ``Origin``, when present, must be this very server (``scheme://<Host>``) -> covers
      browsers that omit Fetch Metadata. ``Origin: null`` is refused.

    Requests with neither header are non-browser clients (curl, scripts) already running
    on the machine that holds the token file, so they are not a new exposure.
    """
    host = _first_header(headers, b"host") or ""
    if _hostname(host) not in _LOOPBACK_NAMES:
        return False

    fetch_site = _first_header(headers, b"sec-fetch-site")
    if fetch_site is not None and fetch_site.strip().lower() not in _SAME_ORIGIN_FETCH_SITES:
        return False

    origin = _first_header(headers, b"origin")
    if origin is not None:
        scheme, sep, netloc = origin.strip().partition("://")
        if not sep or scheme.lower() not in {"http", "https"}:
            return False
        if netloc.lower() != host.strip().lower():
            return False

    return True


class ApiPrefixMiddleware:
    """Strip the ``/api`` prefix and (optionally) attach the gateway bearer token.

    Register with ``app.add_middleware(ApiPrefixMiddleware, bearer_token=...)`` only when
    the gateway itself serves the web UI. Pass ``bearer_token=None`` to strip the prefix
    without ever injecting credentials (e.g. non-loopback binds).
    """

    def __init__(self, app: ASGIApp, *, bearer_token: str | None = None) -> None:
        self.app = app
        self._authorization: bytes | None = (
            f"Bearer {bearer_token}".encode() if bearer_token else None
        )

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] == "http":
            path: str = scope["path"]
            # `/api/` alone (nothing after the slash) is left to the normal 404 path.
            if path.startswith(API_PREFIX + "/") and len(path) > len(API_PREFIX) + 1:
                scope = self._rewrite(scope, path)
        await self.app(scope, receive, send)

    def _rewrite(self, scope: Scope, path: str) -> Scope:
        # Work on a copy: the server owns the original scope dict.
        new_scope: Scope = dict(scope)
        new_scope["path"] = path[len(API_PREFIX) :]
        raw_path = scope.get("raw_path")
        prefix_bytes = (API_PREFIX + "/").encode()
        if isinstance(raw_path, bytes) and raw_path.startswith(prefix_bytes):
            new_scope["raw_path"] = raw_path[len(API_PREFIX) :]
        else:
            # e.g. a percent-encoded prefix; raw_path is optional per the ASGI spec and
            # routing uses `path`, so drop it rather than let the two disagree.
            new_scope.pop("raw_path", None)
        new_scope[API_PREFIXED_SCOPE_KEY] = True

        if self._authorization is not None:
            headers: list[tuple[bytes, bytes]] = list(scope.get("headers", []))
            if _first_header(headers, b"authorization") is None and is_trusted_local_request(
                headers
            ):
                headers.append((b"authorization", self._authorization))
                new_scope["headers"] = headers
        return new_scope
