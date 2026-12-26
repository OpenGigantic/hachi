"""BB-1352: ``JsonTextMiddleware`` repairs JSON bodies and passes everything else through."""

from __future__ import annotations

import asyncio
import json

import pytest
from starlette.types import Message, Receive, Scope, Send

from hachi.gateway.middleware.json_text import JsonTextMiddleware


def _received(body: bytes, *, content_type: str = "application/json", chunk: int = 7) -> bytes:
    """Send *body* in chunks through the middleware, and return what the app received."""
    chunks = [body[i : i + chunk] for i in range(0, len(body), chunk)] or [b""]
    messages: list[Message] = [
        {"type": "http.request", "body": part, "more_body": index < len(chunks) - 1}
        for index, part in enumerate(chunks)
    ]
    messages.append({"type": "http.disconnect"})
    got: list[bytes] = []

    async def receive() -> Message:
        return messages.pop(0)

    async def send(_message: Message) -> None:
        return None

    async def app(scope: Scope, receive: Receive, _send: Send) -> None:
        more = True
        while more:
            message = await receive()
            got.append(message["body"])
            more = message.get("more_body", False)
        assert (await receive())["type"] == "http.disconnect"
        length = dict(scope["headers"])[b"content-length"]
        assert int(length) == len(b"".join(got))

    headers = [
        (b"content-type", content_type.encode()),
        (b"content-length", str(len(body)).encode()),
    ]
    scope: Scope = {"type": "http", "method": "POST", "path": "/", "headers": headers}
    asyncio.run(JsonTextMiddleware(app)(scope, receive, send))
    return b"".join(got)


@pytest.mark.parametrize(
    "body",
    [
        b'{"prompt": "bad \\ud800 text"}',
        b'{"prompt": "bad \\uDfFf text"}',
        b'{"prompt": "bad \xed\xa0\x80 text"}',
        '{"prompt": "bad \ud800 text"}'.encode("utf-16", "surrogatepass"),
    ],
    ids=["escaped", "escaped-low-half", "raw-bytes", "utf-16"],
)
def test_a_lone_surrogate_is_replaced(body: bytes) -> None:
    assert json.loads(_received(body)) == {"prompt": "bad \ufffd text"}


@pytest.mark.parametrize(
    "body",
    [
        b'{"prompt":  "hi",  "n": 1.0}',
        b'{"emoji":  "\\ud83d\\ude00"}',
        '{"emoji":  "\U0001f600"}'.encode(),
        b'{"not json \\ud800',
        b"[" * 100_000 + b'"\\ud800"' + b"]" * 100_000,
        b"",
    ],
    ids=["ascii", "escaped-pair", "utf-8", "invalid", "too-deep", "empty"],
)
def test_any_other_body_arrives_byte_for_byte(body: bytes) -> None:
    assert _received(body, chunk=65_536) == body


@pytest.mark.parametrize(
    "content_type", ["Application/JSON", "application/json; charset=utf-8", "application/ld+json"]
)
def test_every_content_type_that_fastapi_reads_as_json_is_covered(content_type: str) -> None:
    body = b'{"prompt": "\\ud800"}'
    assert json.loads(_received(body, content_type=content_type)) == {"prompt": "\ufffd"}


def test_a_body_that_is_not_json_arrives_byte_for_byte() -> None:
    body = b"--x\r\n\r\n\\ud800 \xed\xa0\x80\r\n--x--"
    assert _received(body, content_type="multipart/form-data; boundary=x") == body
