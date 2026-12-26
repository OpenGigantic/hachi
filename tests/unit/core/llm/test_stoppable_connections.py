"""A connection to a model's server that looks for a Stop between short waits (BB-375)."""

from __future__ import annotations

import threading
from collections.abc import Callable

import httpx
import pytest

from hachi.core.llm import ModelCallStoppedError, pause, stoppable_by
from hachi.core.llm._stop_signal import StoppableBackend, StoppableStream


class _Connection:
    """A connection that says nothing for some reads, and then sends ``answer``."""

    def __init__(self, silent_reads: int) -> None:
        self.silent_reads = silent_reads
        self.written = b""
        self.on_read: Callable[[], None] = lambda: None

    def connect_tcp(self, *_args: object, **_kwargs: object) -> _Connection:
        return self

    def start_tls(self, *_args: object, **_kwargs: object) -> _Connection:
        return self

    def read(self, max_bytes: int, timeout: float | None = None) -> bytes:
        self.on_read()
        self.silent_reads -= 1
        if self.silent_reads < 0:
            return b"answer"[:max_bytes]
        raise httpx.ReadTimeout("timed out") from TimeoutError()

    def write(self, buffer: bytes, timeout: float | None = None) -> None:
        self.written += buffer


def _open(connection: _Connection, *, encrypted: bool) -> StoppableStream:
    stream = StoppableBackend(connection).connect_tcp("model.test", 443)
    return stream.start_tls() if encrypted else stream


@pytest.mark.parametrize("encrypted", [False, True], ids=["plain", "tls"])
def test_stop_ends_a_read(*, encrypted: bool) -> None:
    connection = _Connection(silent_reads=1000)
    stop = threading.Event()
    connection.on_read = stop.set

    with stoppable_by(stop), pytest.raises(ModelCallStoppedError):
        _open(connection, encrypted=encrypted).read(100, timeout=600)

    assert connection.silent_reads == 999


@pytest.mark.parametrize("timeout", [600, None], ids=["limit", "no-limit"])
def test_a_wait_without_a_stop_lasts_until_the_answer(timeout: float | None) -> None:
    assert _open(_Connection(silent_reads=3), encrypted=True).read(100, timeout) == b"answer"


def test_a_wait_still_ends_at_its_own_limit() -> None:
    with pytest.raises(httpx.ReadTimeout):
        _open(_Connection(silent_reads=1000), encrypted=False).read(100, timeout=0.01)


def test_a_connection_that_closes_after_a_stop_does_not_hide_it() -> None:
    """BB-1063: a session that ends closes its connections while a sub-agent still reads."""
    connection = _Connection(silent_reads=0)
    stop = threading.Event()

    def _fail() -> None:
        raise httpx.ReadError("Bad file descriptor")

    def _end_the_session() -> None:
        stop.set()
        _fail()

    with stoppable_by(stop):
        connection.on_read = _fail
        with pytest.raises(httpx.ReadError):
            _open(connection, encrypted=False).read(100, timeout=600)

        connection.on_read = _end_the_session
        with pytest.raises(ModelCallStoppedError):
            _open(connection, encrypted=False).read(100, timeout=600)


def test_nothing_is_sent_after_a_stop() -> None:
    """A connection that is open from an earlier call would cost another request."""
    connection = _Connection(silent_reads=0)
    stream = _open(connection, encrypted=False)
    stop = threading.Event()
    stop.set()

    with stoppable_by(stop):
        with pytest.raises(ModelCallStoppedError):
            stream.write(b"POST")
        with pytest.raises(ModelCallStoppedError):
            _open(connection, encrypted=False)

    assert connection.written == b""


def test_a_stop_after_the_last_byte_does_not_make_the_request_unsent() -> None:
    """BB-556: httpcore ends each request with an empty write, and a Stop could end that."""
    connection = _Connection(silent_reads=0)
    stream = _open(connection, encrypted=False)
    stop = threading.Event()

    with stoppable_by(stop):
        stream.write(b"POST")
        stop.set()
        stream.write(b"")

    assert connection.written == b"POST"


def test_a_turn_inside_another_ends_with_either_stop() -> None:
    outer = threading.Event()
    outer.set()

    with stoppable_by(outer), stoppable_by(threading.Event()):
        with pytest.raises(ModelCallStoppedError):
            pause(60)
    pause(0.001)
