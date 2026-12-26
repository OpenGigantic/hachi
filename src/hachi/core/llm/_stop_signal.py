"""Lets a Stop, or the end of the turn's time, end a model call that waits for its server.

A read from the network can wait for minutes, and closing its connection from another
thread isn't safe: httpcore takes no lock when it closes one. So the thread that reads
waits in short steps, and looks for a Stop and at the clock between them (BB-375, BB-546).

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
_ends_at: ContextVar[float] = ContextVar("hachi.model_calls_end_at", default=math.inf)


class ModelCallStoppedError(ProviderReplyError, anthropic.AnthropicError):
    """A person stopped the turn during a model call, or its time was up.

    It is an ``AnthropicError`` so that the Anthropic SDK passes it on without a retry.
    """

    def __init__(self, detail: str = "The model call was stopped.") -> None:
        super().__init__(detail)


@contextmanager
def stoppable_by(*stops: threading.Event | None, ends_at: float | None = None) -> Iterator[None]:
    """End the model calls made inside this block once one of *stops* is set, or at *ends_at*.

    A block inside another one, such as a sub-agent's turn, ends for either reason.

    Args:
        stops: Each one is set when a person stops the turn, or ends its session.
        ends_at: When the turn's time is up, on the monotonic clock.
    """
    token = _stops.set((*_stops.get(), *(stop for stop in stops if stop is not None)))
    time_token = _ends_at.set(min(_ends_at.get(), math.inf if ends_at is None else ends_at))
    try:
        yield
    finally:
        _ends_at.reset(time_token)
        _stops.reset(token)


def current_stops() -> tuple[threading.Event, ...]:
    """Return what can stop the turn that this thread works for, to pass it to another thread."""
    return _stops.get()


def stop_requested() -> bool:
    """Return whether a person stopped the turn that this thread works for."""
    return any(stop.is_set() for stop in _stops.get())


def seconds_left() -> float:
    """Return how long the turn that this thread works for may still take."""
    return _ends_at.get() - time.monotonic()


def pause(seconds: float) -> None:
    """Wait for *seconds* before a model call is repeated.

    Raises:
        ModelCallStoppedError: A Stop came first.
    """
    can_end = bool(_stops.get()) or _ends_at.get() < math.inf
    step = _STEP_SECONDS if can_end else seconds
    while seconds > 0:
        time.sleep(min(seconds, step))
        seconds -= step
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
    if stop_requested() or time.monotonic() >= _ends_at.get():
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
                # A session that ends closes its connections, also one that is still read.
                _raise_if_stopped()
                # httpcore raises its own ReadTimeout from the socket's error.
                if left <= _STEP_SECONDS or not isinstance(exc.__cause__, TimeoutError):
                    raise

    def write(self, buffer: bytes, timeout: float | None = None) -> None:
        """Write *buffer*, unless a Stop came first.

        httpcore ends a request with an empty write. The request is out by then, so a Stop
        no longer holds that one back, and the call counts as sent (BB-556).

        Raises:
            ModelCallStoppedError: A Stop came first.
        """
        if buffer:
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
