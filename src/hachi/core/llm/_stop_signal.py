"""Lets Stop end a model call that waits for its server.

A read from the network can wait for minutes, and closing its connection from another
thread isn't safe: httpcore takes no lock when it closes one. So the thread that reads
waits in short steps, and looks for a Stop between them (BB-375).

Connecting isn't covered. It has its own limit of 10 seconds.
"""

from __future__ import annotations

import math
import time
from contextlib import contextmanager
from contextvars import ContextVar
from typing import TYPE_CHECKING, Protocol

import anthropic

from hachi.core.llm._provider_reply import ProviderReplyError

if TYPE_CHECKING:
    import threading
    from collections.abc import Iterator

    import httpx

_STEP_SECONDS = 0.25

_stops: ContextVar[tuple[threading.Event, ...]] = ContextVar("hachi.model_call_stops", default=())


class ModelCallStoppedError(ProviderReplyError, anthropic.AnthropicError):
    """A person stopped the turn during a model call.

    It is an ``AnthropicError`` so that the Anthropic SDK passes it on without a retry.
    """

    def __init__(self) -> None:
        super().__init__("The model call was stopped.")


@contextmanager
def stoppable_by(stop: threading.Event | None) -> Iterator[None]:
    """End the model calls made inside this block once *stop* is set.

    A block inside another one, such as a sub-agent's turn, ends for either event.
    """
    token = _stops.set((*_stops.get(), stop) if stop is not None else _stops.get())
    try:
        yield
    finally:
        _stops.reset(token)


def stop_requested() -> bool:
    """Return whether a person stopped the turn that this thread works for."""
    return any(stop.is_set() for stop in _stops.get())


def pause(seconds: float) -> None:
    """Wait for *seconds* before a model call is repeated.

    Raises:
        ModelCallStoppedError: A Stop came first.
    """
    while seconds > 0:
        time.sleep(min(seconds, _STEP_SECONDS))
        seconds -= _STEP_SECONDS
        _raise_if_stopped()


def make_stoppable(client: httpx.Client) -> None:
    """Make every connection that *client* opens from now on look for a Stop.

    httpx has no public setting for this, so it replaces a private attribute of each
    connection pool: the client's own, and one for each proxy.
    """
    for transport in (client._transport, *client._mounts.values()):
        pool = getattr(transport, "_pool", None)
        if pool is not None and hasattr(pool, "_network_backend"):
            pool._network_backend = StoppableBackend(pool._network_backend)


def _raise_if_stopped() -> None:
    if stop_requested():
        raise ModelCallStoppedError


class _Stream(Protocol):
    """The parts of ``httpcore.NetworkStream`` that are used here."""

    def read(self, max_bytes: int, timeout: float | None = None) -> bytes: ...
    def write(self, buffer: bytes, timeout: float | None = None) -> None: ...
    def start_tls(self, *args: object, **kwargs: object) -> _Stream: ...


class _Backend(Protocol):
    """The part of ``httpcore.NetworkBackend`` that is used here."""

    def connect_tcp(self, *args: object, **kwargs: object) -> _Stream: ...


class StoppableStream:
    """A network connection whose reads and writes look for a Stop."""

    def __init__(self, stream: _Stream) -> None:
        self._stream = stream

    def __getattr__(self, name: str) -> object:
        """Leave everything else, such as ``close``, to the connection."""
        return getattr(self._stream, name)

    def read(self, max_bytes: int, timeout: float | None = None) -> bytes:
        """Read like the connection does, with the same error when *timeout* runs out.

        Raises:
            ModelCallStoppedError: A Stop came first.
        """
        deadline = math.inf if timeout is None else time.monotonic() + timeout
        while True:
            _raise_if_stopped()
            left = deadline - time.monotonic()
            try:
                return self._stream.read(max_bytes, timeout=max(0.001, min(left, _STEP_SECONDS)))
            except Exception as exc:
                # httpcore raises its own ReadTimeout from the socket's error.
                if left <= _STEP_SECONDS or not isinstance(exc.__cause__, TimeoutError):
                    raise

    def write(self, buffer: bytes, timeout: float | None = None) -> None:
        """Write *buffer*, unless a Stop came first.

        Raises:
            ModelCallStoppedError: A Stop came first.
        """
        _raise_if_stopped()
        self._stream.write(buffer, timeout)

    def start_tls(self, *args: object, **kwargs: object) -> StoppableStream:
        """Encrypt the connection. The result looks for a Stop too."""
        return StoppableStream(self._stream.start_tls(*args, **kwargs))


class StoppableBackend:
    """Opens connections that look for a Stop."""

    def __init__(self, backend: _Backend) -> None:
        self._backend = backend

    def __getattr__(self, name: str) -> object:
        """Leave everything else to the backend."""
        return getattr(self._backend, name)

    def connect_tcp(self, *args: object, **kwargs: object) -> StoppableStream:
        """Open a connection, unless a Stop came first.

        Raises:
            ModelCallStoppedError: A Stop came first.
        """
        _raise_if_stopped()
        return StoppableStream(self._backend.connect_tcp(*args, **kwargs))
