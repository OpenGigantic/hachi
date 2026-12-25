"""``hachi serve``: opening or refreshing a page shows the web UI, not an API response.

Four pages share a URL with a ``GET`` API route: ``/approvals``, ``/integrations``,
``/memory`` and ``/skills``. The API route won, so refreshing one of those pages showed
the JSON of a 401 (BB-1351). ``PageNavigationMiddleware`` answers a browser's page load
with the web UI and leaves every other request to the API.
"""

from __future__ import annotations

import re
from collections.abc import Iterator
from pathlib import Path

import pytest
from fastapi.routing import APIRoute
from fastapi.testclient import TestClient

from hachi.gateway.control_plane import GatewayControlPlane
from hachi.gateway.fastapi_app import create_gateway_app
from hachi.gateway.middleware.page_navigation import PAGE_PATHS

_INDEX_HTML = "<html><body><!--SPA-ROOT-MARKER--></body></html>"
_TOKEN = "page-navigation-test-token"
_AUTHORIZED = {"Authorization": f"Bearer {_TOKEN}"}
_HTML_ACCEPT = "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8"
_CLASHING_PAGES = ("/approvals", "/integrations", "/memory", "/skills")
_ROUTE_TREE = Path(__file__).parents[2] / "frontend" / "src" / "routeTree.gen.ts"

#: What a browser sends for a page load on localhost or HTTPS, and on other plain HTTP
#: hosts, where it leaves out the ``Sec-Fetch-*`` headers.
_PAGE_LOADS = {
    "secure-context": {
        "Accept": _HTML_ACCEPT,
        "Sec-Fetch-Mode": "navigate",
        "Sec-Fetch-Dest": "document",
        "Upgrade-Insecure-Requests": "1",
    },
    "plain-http-host": {"Accept": _HTML_ACCEPT, "Upgrade-Insecure-Requests": "1"},
}

#: What clients that aren't loading a page send. ``java`` is the default ``Accept`` of
#: Java's ``HttpURLConnection``, which names ``text/html`` although no browser is involved.
_API_CALLS = {
    "no-accept-preference": {"Accept": "*/*"},
    "json": {"Accept": "application/json"},
    "java": {"Accept": "text/html, image/gif, image/jpeg, *; q=.2, */*; q=.2"},
    "browser-fetch": {"Accept": "*/*", "Sec-Fetch-Mode": "cors", "Sec-Fetch-Dest": "empty"},
}


@pytest.fixture()
def dist(tmp_path: Path) -> Path:
    directory = tmp_path / "dist"
    directory.mkdir()
    (directory / "index.html").write_text(_INDEX_HTML, encoding="utf-8")
    return directory


def _control_plane() -> GatewayControlPlane:
    return GatewayControlPlane(
        get_memory=lambda: {"facts": ["a private fact"]},
        get_skills=lambda: [{"id": "private-skill"}],
    )


@pytest.fixture()
def client(dist: Path) -> Iterator[TestClient]:
    app = create_gateway_app(_control_plane(), auth_token=_TOKEN, frontend_dist=dist)
    with TestClient(app, raise_server_exceptions=False) as test_client:
        yield test_client


@pytest.fixture()
def api_only_client() -> Iterator[TestClient]:
    """The same gateway without a web UI, whose answers API clients must keep getting."""
    app = create_gateway_app(_control_plane(), auth_token=_TOKEN)
    with TestClient(app, raise_server_exceptions=False) as test_client:
        yield test_client


@pytest.mark.parametrize("headers", _PAGE_LOADS.values(), ids=_PAGE_LOADS)
@pytest.mark.parametrize("suffix", ["", "/", "?tab=all"])
@pytest.mark.parametrize("page", sorted(PAGE_PATHS))
def test_a_page_load_gets_the_web_ui(
    client: TestClient, page: str, suffix: str, headers: dict[str, str]
) -> None:
    response = client.get(page + suffix, headers=headers)
    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/html")
    assert response.text == _INDEX_HTML


@pytest.mark.parametrize("headers", _API_CALLS.values(), ids=_API_CALLS)
@pytest.mark.parametrize("route", _CLASHING_PAGES)
def test_an_api_client_gets_the_same_answers_as_without_a_web_ui(
    client: TestClient, api_only_client: TestClient, route: str, headers: dict[str, str]
) -> None:
    anonymous = client.get(route, headers=headers)
    assert anonymous.status_code == 401
    assert anonymous.json() == api_only_client.get(route, headers=headers).json()

    authorized = client.get(route, headers=headers | _AUTHORIZED)
    expected = api_only_client.get(route, headers=headers | _AUTHORIZED)
    assert authorized.status_code == expected.status_code != 401
    assert authorized.json() == expected.json()


def test_a_token_always_means_an_api_call(client: TestClient) -> None:
    """A browser never adds a token to a page load, so a request that has one gets data."""
    page_load = _PAGE_LOADS["secure-context"]
    authorized = client.get("/skills", headers=page_load | _AUTHORIZED)
    rejected = client.get("/skills", headers=page_load | {"Authorization": "Bearer wrong"})
    assert authorized.json()[0]["id"] == "private-skill"
    assert rejected.status_code == 401


@pytest.mark.parametrize("headers", _API_CALLS.values(), ids=_API_CALLS)
def test_an_api_client_without_a_token_keeps_its_data_in_no_auth_mode(
    dist: Path, monkeypatch: pytest.MonkeyPatch, headers: dict[str, str]
) -> None:
    monkeypatch.setenv("HACHI_GATEWAY_NO_AUTH", "1")
    app = create_gateway_app(_control_plane(), frontend_dist=dist)
    with TestClient(app, raise_server_exceptions=False) as no_auth_client:
        response = no_auth_client.get("/skills", headers=headers)
    assert response.json()[0]["id"] == "private-skill"


def test_other_requests_to_a_page_url_reach_the_api(client: TestClient) -> None:
    page_load = _PAGE_LOADS["secure-context"]
    assert client.post("/memory", headers=page_load, json={}).status_code != 200
    assert client.get("/api/skills", headers=page_load).status_code == 401
    assert client.get("/sessions", headers=page_load).status_code == 401


def test_opening_the_oauth_callback_in_a_browser_reaches_the_api(
    client: TestClient, api_only_client: TestClient
) -> None:
    """``/integrations/oauth/callback`` is a page load that the API has to answer."""
    url = "/integrations/oauth/callback?state=unknown&code=x"
    headers = _PAGE_LOADS["secure-context"]
    response = client.get(url, headers=headers)
    assert response.text != _INDEX_HTML
    assert response.text == api_only_client.get(url, headers=headers).text


def test_a_cache_keeps_the_page_and_the_data_apart(client: TestClient) -> None:
    response = client.get("/skills", headers=_PAGE_LOADS["secure-context"])
    varies_on = {name.strip().lower() for name in response.headers["vary"].split(",")}
    assert {"accept", "authorization", "sec-fetch-mode"} <= varies_on
    assert response.headers["cache-control"] == "no-cache"


def test_without_a_web_ui_a_page_load_reaches_the_api(api_only_client: TestClient) -> None:
    response = api_only_client.get("/skills", headers=_PAGE_LOADS["secure-context"])
    assert response.status_code == 401


def test_every_page_of_the_web_ui_is_listed() -> None:
    """A new page fails here until it is listed, so it can't clash with an API route."""
    block = re.search(r"fullPaths:(.*?)fileRoutesByTo", _ROUTE_TREE.read_text("utf-8"), re.S)
    assert block is not None
    pages = {path.rstrip("/") for path in re.findall(r"'(/[^']*)'", block.group(1))} - {""}
    assert pages == PAGE_PATHS


def test_the_known_clashes_are_the_only_ones(client: TestClient) -> None:
    routes = {
        route.path.rstrip("/")
        for route in client.app.routes  # type: ignore[attr-defined]
        if isinstance(route, APIRoute) and "GET" in route.methods
    }
    assert routes & PAGE_PATHS == set(_CLASHING_PAGES)
