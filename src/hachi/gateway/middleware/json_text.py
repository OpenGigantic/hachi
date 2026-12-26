r"""Repair lone surrogates in JSON request bodies before a route parses them.

A JSON body can escape half of a surrogate pair (``"\ud800"``), and the text it decodes
to can't be encoded as UTF-8. It failed wherever it went next: a model request, a
database write, or the response that repeats it. One message like that also broke its
session for good (BB-1352). ``hachi.core.llm.repair_text`` defines what it becomes.

The middleware covers every route, so a new route needs no code of its own. Forms, uploads,
query strings, and paths don't need it: they are decoded with replacement characters.

Pure ASGI, like the other middleware here, so that responses can stream. The body is read
in full first, as FastAPI does before it parses JSON.
"""

from __future__ import annotations

import json
import re

from starlette.datastructures import Headers, MutableHeaders
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from hachi.core.llm import repair_json

#: An escaped surrogate, or one written as if UTF-8 allowed it. Escaped pairs match too.
_SURROGATE = re.compile(rb"\\u[dD][89a-fA-F]|\xed[\xa0-\xbf]")


class JsonTextMiddleware:
    """Hand routes a JSON body without lone surrogates; pass everything else through."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http" or not _is_json(Headers(scope=scope)):
            await self.app(scope, receive, send)
            return

        chunks: list[bytes] = []
        while True:
            message = await receive()
            if message["type"] != "http.request":
                # The client left before it sent the whole body.
                return
            chunks.append(message.get("body", b""))
            if not message.get("more_body", False):
                break
        body = b"".join(chunks)
        repaired = _repaired(body)
        if repaired is not body:
            scope = {**scope}
            MutableHeaders(scope=scope)["Content-Length"] = str(len(repaired))

        body_sent = False

        async def replay() -> Message:
            nonlocal body_sent
            if body_sent:
                return await receive()
            body_sent = True
            return {"type": "http.request", "body": repaired, "more_body": False}

        await self.app(scope, replay, send)


def _is_json(headers: Headers) -> bool:
    return "json" in headers.get("content-type", "").lower()


def _repaired(body: bytes) -> bytes:
    """Return *body* without lone surrogates, or *body* itself when it has none."""
    if json.detect_encoding(body).startswith("utf-8") and not _SURROGATE.search(body):
        return body
    try:
        value = json.loads(body)
        repaired = repair_json(value)
    except (ValueError, RecursionError):
        # Not valid JSON, so the route rejects it.
        return body
    return body if repaired is value else json.dumps(repaired).encode()
