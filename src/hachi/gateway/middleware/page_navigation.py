"""Answer a browser's page load with the web UI when an API route has the same URL.

``hachi serve`` serves the web UI and the API on one port, and API routes match first.
Four pages share their URL with a ``GET`` route: ``/approvals``, ``/integrations``,
``/memory`` and ``/skills``. Moving between pages inside the UI makes no request for the
page, but a refresh or a direct link does, and it got the route's JSON (BB-1413).

The middleware sends a request to ``index.html`` only when it is a page load: a ``GET``
for a page in :data:`PAGE_PATHS`, without a token, with the headers browsers send when
they open a page. Any other request reaches the API unchanged. ``Accept: text/html``
isn't enough on its own, because some HTTP libraries send it by default.

The page is the same public ``index.html`` that ``/`` returns, so no data is served
without a token.
"""

from __future__ import annotations

from starlette.datastructures import Headers, MutableHeaders
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from hachi.gateway.middleware.api_prefix import API_PREFIXED_SCOPE_KEY

#: Every page of the web UI except ``/``, which has its own route. A test compares this
#: with the routes in ``frontend/src/routeTree.gen.ts``.
PAGE_PATHS = frozenset(
    {
        "/approvals",
        "/authoring",
        "/conversation",
        "/integrations",
        "/memory",
        "/og",
        "/review",
        "/run",
        "/settings",
        "/settings/general",
        "/settings/models",
        "/settings/permissions",
        "/settings/spending",
        "/settings/voice",
        "/skills",
        "/work",
    }
)

#: The request headers that decide between the page and the API's answer.
_DECIDING_HEADERS = ("Accept", "Authorization", "Sec-Fetch-Mode", "Upgrade-Insecure-Requests")


class PageNavigationMiddleware:
    """Serve ``index.html`` for a browser's page load of a web UI page.

    Register with ``app.add_middleware(PageNavigationMiddleware)`` only when the gateway
    itself serves the web UI, and before ``ApiPrefixMiddleware`` so that it runs after it.
    """

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if not _is_page_load(scope):
            await self.app(scope, receive, send)
            return

        async def send_page(message: Message) -> None:
            if message["type"] == "http.response.start":
                headers = MutableHeaders(scope=message)
                headers["Cache-Control"] = "no-cache"
                for name in _DECIDING_HEADERS:
                    headers.add_vary_header(name)
            await send(message)

        page_scope: Scope = {**scope, "path": "/index.html", "raw_path": b"/index.html"}
        await self.app(page_scope, receive, send_page)


def _is_page_load(scope: Scope) -> bool:
    """Return whether a browser is opening a web UI page, rather than a client calling the API."""
    if scope["type"] != "http" or scope["method"] != "GET" or API_PREFIXED_SCOPE_KEY in scope:
        return False
    if scope["path"].removesuffix("/") not in PAGE_PATHS:
        return False
    headers = Headers(scope=scope)
    if "authorization" in headers or "text/html" not in headers.get("accept", ""):
        return False
    # Browsers leave out Sec-Fetch-Mode on a plain HTTP host other than localhost.
    fetch_mode = headers.get("sec-fetch-mode")
    if fetch_mode is None:
        return headers.get("upgrade-insecure-requests") == "1"
    return fetch_mode == "navigate"
