"""`hachi serve` — the bundled web UI must be able to reach the gateway API.

The UI calls ``/api/<route>`` (``frontend/src/lib/data/client.ts``: ``API_BASE`` defaults to
``/api``). In dev, Vite strips the prefix and injects the bearer token; in Docker, nginx does.
Under ``hachi serve`` the gateway serves the SPA itself on the same port and has no ``/api``
routes, so every UI call 404'd (and would have been a 401 once routed, because the browser
holds no token). ``ApiPrefixMiddleware`` plays the proxy's role, but only for ``/api/`` calls
and only where it is safe to.

These tests drive the real app through ``create_gateway_app``; the ASGI-level edge cases live
in ``test_api_prefix_middleware.py``.
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from hachi.gateway.control_plane import GatewayControlPlane
from hachi.gateway.fastapi_app import create_gateway_app

SPA_MARKER = "<!--SPA-ROOT-MARKER-->"
_TOKEN = "serve-ui-test-token"
_LOCAL_ORIGIN = "http://127.0.0.1:8787"


def _capabilities() -> list[dict[str, Any]]:
    """A protected route's payload (``GET /capabilities`` requires the bearer token)."""
    return [
        {
            "id": "probe",
            "kind": "native_integration",
            "enabled": False,
            "configured": True,
            "auth_type": "oauth2",
            "connected": True,
            "status": "connected",
        }
    ]


@pytest.fixture()
def dist(tmp_path: Path) -> Path:
    d = tmp_path / "dist"
    d.mkdir()
    (d / "index.html").write_text(f"<html><body>{SPA_MARKER}</body></html>", encoding="utf-8")
    return d


@contextmanager
def _client(
    dist: Path | None,
    *,
    bind_host: str | None = "127.0.0.1",
    token: str | None = _TOKEN,
    base_url: str = _LOCAL_ORIGIN,
) -> Iterator[TestClient]:
    cp = GatewayControlPlane(get_capabilities=_capabilities)
    app = create_gateway_app(cp, auth_token=token, bind_host=bind_host, frontend_dist=dist)
    with TestClient(app, base_url=base_url, raise_server_exceptions=False) as c:
        yield c


def test_api_prefixed_public_route_reaches_the_gateway(dist: Path) -> None:
    """``/api/health`` is ``/health`` — the UI's call shape now resolves."""
    with _client(dist) as client:
        direct = client.get("/health")
        via_api = client.get("/api/health")
    assert via_api.status_code == 200
    assert SPA_MARKER not in via_api.text
    assert via_api.json() == direct.json()


def test_ui_calls_are_authenticated_by_the_gateway_not_the_browser(dist: Path) -> None:
    """Same-origin ``/api/`` calls carry no token from the browser, yet succeed (loopback)."""
    with _client(dist) as client:
        resp = client.get("/api/capabilities")
    assert resp.status_code == 200
    assert resp.json()[0]["id"] == "probe"


def test_unprefixed_protected_routes_still_require_the_token(dist: Path) -> None:
    """The shim is opt-in per request: plain API clients are unchanged."""
    with _client(dist) as client:
        assert client.get("/capabilities").status_code == 401
        ok = client.get("/capabilities", headers={"Authorization": f"Bearer {_TOKEN}"})
        assert ok.status_code == 200


def test_explicit_credentials_are_not_replaced(dist: Path) -> None:
    with _client(dist) as client:
        resp = client.get("/api/capabilities", headers={"Authorization": "Bearer wrong"})
    assert resp.status_code == 401


@pytest.mark.parametrize(
    "headers",
    [
        {"Origin": "http://evil.example"},
        {"Origin": "null"},
        {"Origin": "http://127.0.0.1:5173"},
        {"Sec-Fetch-Site": "cross-site"},
        {"Sec-Fetch-Site": "same-site"},
    ],
)
def test_pages_on_other_origins_cannot_borrow_the_token(
    dist: Path, headers: dict[str, str]
) -> None:
    with _client(dist) as client:
        resp = client.get("/api/capabilities", headers=headers)
    assert resp.status_code == 401


def test_dns_rebinding_host_cannot_borrow_the_token(dist: Path) -> None:
    with _client(dist, base_url="http://evil.example:8787") as client:
        resp = client.get("/api/capabilities")
    assert resp.status_code == 401


def test_non_loopback_bind_never_injects_a_token(dist: Path) -> None:
    """On a network-facing bind the prefix is stripped but nothing authenticates for you."""
    with _client(dist, bind_host="0.0.0.0") as client:  # noqa: S104
        assert client.get("/api/capabilities").status_code == 401
        ok = client.get("/api/capabilities", headers={"Authorization": f"Bearer {_TOKEN}"})
        assert ok.status_code == 200


def test_missing_route_under_the_prefix_is_a_404_not_the_spa(dist: Path) -> None:
    with _client(dist) as client:
        resp = client.get("/api/definitely-not-a-route")
    assert resp.status_code == 404
    assert SPA_MARKER not in (resp.text or "")


def test_no_auth_mode_still_strips_the_prefix(dist: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("HACHI_GATEWAY_NO_AUTH", "1")
    with _client(dist, token=None) as client:
        assert client.get("/api/capabilities").status_code == 200


def test_without_a_frontend_the_prefix_is_not_special() -> None:
    """``hachi gateway`` (no UI mounted) is unchanged: there is no ``/api`` shim."""
    with _client(None) as client:
        assert client.get("/health").status_code == 200
        assert client.get("/api/health").status_code == 404
