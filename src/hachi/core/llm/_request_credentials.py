"""Keeps the key of a model call with the server that it is for, and out of error messages.

A redirect would take the key, and often the chat, to another server (BB-656). Some servers
repeat the key in an error, which Hachi shows and logs (BB-657).
"""

from __future__ import annotations

import re
from typing import TYPE_CHECKING

import httpx

if TYPE_CHECKING:
    from collections.abc import Iterable

_SECRET_WORDS = ("auth", "key", "token", "secret", "cookie")
# A shorter value can be an ordinary word of the message.
_SHORTEST_SECRET = 8
# These describe the bytes that the server sent, not the body that is left.
_BODY_HEADERS = ("content-encoding", "content-length", "transfer-encoding")
_LONGEST_PATH = 200


def describe_redirect(response: httpx.Response, server: str) -> str:
    """Say where *server* sends the request on to, or return "" if it doesn't."""
    if not response.has_redirect_location:
        return ""
    try:
        target = response.request.url.join(response.headers["location"])
    except httpx.InvalidURL:
        address = "an address that Hachi can't read"
    else:
        port = f":{target.port}" if target.port else ""
        address = f"{target.scheme}://{target.host}{port}{target.path[:_LONGEST_PATH]}"
    return (
        f"{server} sends requests on to {address}. Hachi doesn't follow, because your key "
        "and your messages would go there. If that is your provider's new address, set "
        "provider.base_url in settings.toml to it."
    )


def read_secrets(headers: httpx.Headers) -> tuple[bytes, ...]:
    """Return the values in *headers* that let someone use the user's account."""
    values = (
        value.rpartition(" ")[2]
        for name, value in headers.items()
        if any(word in name for word in _SECRET_WORDS)
    )
    return tuple(value.encode() for value in values if len(value) >= _SHORTEST_SECRET)


def hide_secrets(text: bytes, secrets: Iterable[bytes]) -> bytes:
    """Return *text* with ``***`` in place of each of the *secrets*, also where JSON escapes it."""
    for secret in secrets:
        text = re.sub(b"".join(map(_in_json, secret)), b"***", text)
    return text


def _in_json(code: int) -> bytes:
    """Return a pattern for one character, as it is or as a JSON encoder may write it."""
    character = bytes([code])
    backslash = rb"\\?" if character in b'/"\\' else b""
    return b"(?:%s%s|\\\\u(?i:%04x))" % (backslash, re.escape(character), code)


def without_secrets(response: httpx.Response, secrets: Iterable[bytes]) -> httpx.Response:
    """Return the whole *response*, which is closed then, without the *secrets* in it."""
    body = hide_secrets(response.read(), secrets)
    response.close()
    headers = [pair for pair in response.headers.multi_items() if pair[0] not in _BODY_HEADERS]
    return httpx.Response(
        response.status_code, headers=headers, content=body, request=response.request
    )
