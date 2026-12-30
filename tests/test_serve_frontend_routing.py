"""`hachi serve` frontend routing: the web UI must actually be reachable.

Two defects found by running the real server:

* `GET /` returned the gateway's service descriptor JSON even when the
  SPA was mounted, because the descriptor route is registered before the static
  mount and therefore wins the match. Every user following the "Web UI:
  http://…" URL that `hachi serve` prints got JSON and concluded the UI was broken.
* Starlette's `StaticFiles(html=True)` resolves directory-like paths to
  `index.html`, but it does **not** fall back for arbitrary deep paths. Every SPA
  route (`/conversation`, `/memory`, …) 404'd on refresh or direct link.

The earlier test that "covered" this asserted `"Hachi" in response.text`,
which the JSON descriptor also satisfies, so it passed against the broken
behavior and never verified the SPA at all.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from hachi.gateway.control_plane import GatewayControlPlane
from hachi.gateway.fastapi_app import create_gateway_app

SPA_MARKER = "<!--SPA-ROOT-MARKER-->"


@pytest.fixture()
def dist(tmp_path: Path) -> Path:
    d = tmp_path / "dist"
    d.mkdir()
    (d / "index.html").write_text(f"<html><body>{SPA_MARKER}</body></html>", encoding="utf-8")
    assets = d / "assets"
    assets.mkdir()
    (assets / "app.js").write_text("console.log('hachi')", encoding="utf-8")
    return d


@pytest.fixture()
def client(dist: Path):
    app = create_gateway_app(GatewayControlPlane(), frontend_dist=dist)
    with TestClient(app, raise_server_exceptions=False) as c:
        yield c


def _is_spa(resp) -> bool:
    return SPA_MARKER in (resp.text or "")


def test_root_serves_the_spa_not_the_service_descriptor(client) -> None:
    """The root path "/" is the web UI when a frontend is mounted."""
    resp = client.get("/")
    assert resp.status_code == 200
    assert _is_spa(resp), f"'/' did not serve the SPA: {(resp.text or '')[:120]}"


#: SPA routes that do NOT collide with a gateway API path.
UNCOLLIDED_SPA_ROUTES = (
    "/conversation",
    "/settings",
    "/review",
    "/work",
    "/og",
    "/run",
    "/authoring",
)

#: SPA routes that DO collide: the gateway owns the same path, so API clients get the API.
COLLIDED_SPA_ROUTES = ("/memory", "/skills", "/approvals", "/integrations")


def test_deep_links_fall_back_to_index_html(client) -> None:
    """Client-side routes must survive a refresh or a direct link."""
    for route in UNCOLLIDED_SPA_ROUTES:
        resp = client.get(route)
        assert resp.status_code == 200, f"{route} -> {resp.status_code}"
        assert _is_spa(resp), f"{route} did not fall back to index.html"


def test_known_spa_route_collisions(client) -> None:
    """A plain request to a URL that a page and an API route share gets the API's answer.

    ``/memory``, ``/skills``, ``/approvals`` and ``/integrations`` are each both a
    frontend page and a REST endpoint. API routes are registered first, so API clients
    keep their answers. A browser's page load gets the web UI instead (BB-1413), which
    ``tests/integration/test_serve_page_navigation.py`` covers.
    """
    for route in COLLIDED_SPA_ROUTES:
        resp = client.get(route)
        assert not _is_spa(resp), (
            f"{route} unexpectedly served the SPA. If that is now true, the "
            "collision was fixed and this route belongs in UNCOLLIDED_SPA_ROUTES"
        )


def test_real_assets_are_still_served(client) -> None:
    """The fallback must not shadow files that actually exist."""
    resp = client.get("/assets/app.js")
    assert resp.status_code == 200
    assert "console.log" in resp.text


@pytest.mark.parametrize("accept", ["*/*", "text/html,*/*;q=0.8"])
@pytest.mark.parametrize("name", ["work-0ld.js", "work-0ld.css"])
def test_a_missing_asset_is_not_the_web_ui(client, name: str, accept: str) -> None:
    """BB-1482: a page of an older version got index.html as a script."""
    resp = client.get(f"/assets/{name}", headers={"Accept": accept})
    assert resp.status_code == 404
    assert not _is_spa(resp)


@pytest.mark.parametrize("page", ["/", "/work", "/no/such/page"])
def test_a_browser_asks_again_for_the_entry_document(client, page: str) -> None:
    """BB-1482: a kept index.html names scripts that an update removed."""
    resp = client.get(page)
    assert _is_spa(resp)
    assert resp.headers["cache-control"] == "no-cache"


def test_unknown_api_prefix_does_not_get_html(client) -> None:
    """An API path that does not exist stays a 404, not a confusing HTML body."""
    resp = client.get("/api/definitely-not-a-route")
    assert resp.status_code == 404
    assert not _is_spa(resp)


@pytest.mark.parametrize(
    "path",
    [
        "/approvals/nonexistent/action",
        "/authoring/nonexistent",
        "/channels/nonexistent",
        "/files/nonexistent/content",
        "/integrations/nonexistent/status",
        "/interactions/nonexistent",
        "/jarvis/nonexistent",
        "/og/nonexistent",
        "/permissions/nonexistent",
        "/runs/nonexistent/events",
        "/runtime/nonexistent",
        "/schedules/nonexistent",
        "/skills/nonexistent",
        "/spend/nonexistent",
        "/subagents/nonexistent",
        "/voice/nonexistent",
    ],
)
def test_unknown_gateway_api_subpaths_return_404_not_spa(client, path: str) -> None:
    """Missing endpoints under any gateway API prefix return 404 rather than index.html."""
    resp = client.get(path)
    assert resp.status_code == 404, f"{path} returned {resp.status_code}"
    assert not _is_spa(resp), f"{path} fell back to index.html"


def test_every_gateway_api_prefix_is_excluded_from_spa_fallback(client) -> None:
    """The SPA fallback lists exactly the gateway's multi-segment API namespaces.

    The namespaces come from the routes the gateway registers, so a namespace without an
    entry fails, and an entry with no multi-segment route fails too. ``/api/`` is the
    UI-facing prefix the middleware strips, so it has no route of its own.
    """
    from fastapi.routing import APIRoute

    from hachi.gateway.fastapi_app import _SPAStaticFiles
    from hachi.gateway.middleware.api_prefix import API_PREFIX

    api_prefixes = {
        f"{parts[0]}/"
        for route in client.app.routes
        if isinstance(route, APIRoute)
        for parts in [route.path.strip("/").split("/")]
        if len(parts) > 1 and parts[0]
    }
    expected = api_prefixes | {f"{API_PREFIX.strip('/')}/"}
    listed = set(_SPAStaticFiles._NON_SPA_PREFIXES)
    missing = expected - listed
    extra = listed - expected
    assert not missing, f"API prefixes missing from _NON_SPA_PREFIXES: {sorted(missing)}"
    assert not extra, f"Entries in _NON_SPA_PREFIXES with no API route: {sorted(extra)}"


def test_service_descriptor_remains_reachable_at_status(client) -> None:
    """The descriptor moved off "/" but must stay reachable."""
    resp = client.get("/status")
    assert resp.status_code == 200
    payload = json.loads(resp.text)
    assert payload["service"] == "Hachi Gateway"
    assert payload["health"] == "/health"


def test_api_routes_still_take_precedence_over_the_spa() -> None:
    """Mounting at "/" must not swallow the API."""
    app = create_gateway_app(GatewayControlPlane(), frontend_dist=None)
    with TestClient(app, raise_server_exceptions=False) as c:
        assert c.get("/health").status_code == 200


def test_root_serves_descriptor_when_no_frontend_mounted() -> None:
    """Without a frontend, "/" keeps returning the service descriptor."""
    app = create_gateway_app(GatewayControlPlane(), frontend_dist=None)
    with TestClient(app, raise_server_exceptions=False) as c:
        resp = c.get("/")
    assert resp.status_code == 200
    assert json.loads(resp.text)["service"] == "Hachi Gateway"
