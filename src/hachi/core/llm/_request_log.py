"""Keeps what Hachi knows about its requests to a model, for the calls that don't finish.

A provider says at the end of an answer what the call used. When a Stop or a broken
connection comes first, only the request and the part of the answer that had arrived can
tell what will be on the bill (BB-556). ``ModelHttpClient`` writes the log, because it sees
each request of each client, with every retry and every fallback.
"""

from __future__ import annotations

import json
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from typing import TYPE_CHECKING

import httpcore
import httpx

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator, Mapping

_CHAT_PATHS = ("/chat/completions", "/messages")  # OpenAI's and Anthropic's


class LoggedRequest:
    """One request to a model's server, and how far its answer got.

    Attributes:
        model: The model that it asks, or an empty string when it isn't a chat request.
        address: Where it goes.
        is_sent: Whether all of it is out.
        is_answered: Whether the server has opened an answer that isn't an error.
        was_stopped: Whether a Stop, the turn's time limit, or the limit for this wait ended the
            wait for the answer.
        headers: The headers of the answer.
        body: The part of the answer that has arrived, as it was sent.
    """

    def __init__(self, model: str, address: str = "") -> None:
        """Log a request that isn't out yet.

        Args:
            model: The attribute of the same name.
            address: The attribute of the same name.
        """
        self.model = model
        self.address = address
        self.is_sent = False
        self.is_answered = False
        self.was_stopped = False
        self.headers = httpx.Headers()
        self.body = bytearray()

    @property
    def is_billed(self) -> bool:
        """Whether the provider bills it, as far as Hachi can tell.

        It does once it has begun to answer. It also does when it was still working on the
        answer and Hachi stopped waiting, because the server had the whole request.
        """
        return bool(self.model) and (self.is_answered or (self.is_sent and self.was_stopped))

    @property
    def answer(self) -> str:
        """The part of the answer that has arrived, or nothing if it can't be decompressed."""
        try:
            return httpx.Response(200, headers=self.headers, content=bytes(self.body)).text
        except httpx.DecodingError:
            return ""

    def follow(self, event: str, info: Mapping[str, object]) -> None:
        """Note when the request is out. httpcore calls this through its ``trace`` extension."""
        request = info.get("request")
        if event.endswith("receive_response_headers.started") and (
            isinstance(request, httpcore.Request) and request.method != b"CONNECT"
        ):
            self.is_sent = True


@dataclass(frozen=True, slots=True)
class _RequestLog:
    """The requests of one block, and what to do before it sends each one."""

    before_each: Callable[[LoggedRequest], None] | None
    requests: list[LoggedRequest] = field(default_factory=list)


_log: ContextVar[_RequestLog | None] = ContextVar("hachi.model_requests", default=None)


@contextmanager
def log_requests(
    before_each: Callable[[LoggedRequest], None] | None = None,
) -> Iterator[list[LoggedRequest]]:
    """Log the requests that model clients send inside this block, on this thread.

    Args:
        before_each: Runs before each request, also those of a new try or a fallback, which
            can go to another model. The request isn't sent if it raises an error.
    """
    log = _RequestLog(before_each)
    token = _log.set(log)
    try:
        yield log.requests
    finally:
        _log.reset(token)


def has_logged_requests() -> bool:
    """Return whether the block that this runs in has sent, or tried to send, a request."""
    log = _log.get()
    return log is not None and bool(log.requests)


def log_request(request: httpx.Request) -> LoggedRequest:
    """Return the entry for *request*, which is in the log if there is one."""
    log = _log.get()
    if log is None:
        return LoggedRequest("")
    is_chat = request.url.path.endswith(_CHAT_PATHS)
    model = str(json.loads(request.content)["model"]) if is_chat else ""
    logged = LoggedRequest(model, str(request.url))
    if log.before_each is not None:
        log.before_each(logged)
    request.extensions["trace"] = logged.follow
    log.requests.append(logged)
    return logged
