"""Let a service manager, or a terminal that closes, stop Hachi in order.

systemd, launchd, Docker, and ``timeout`` send SIGTERM, and a terminal that closes sends SIGHUP.
Without a handler, both end the process before any ``finally`` runs (BB-539). A signal that the
caller chose to ignore, as ``nohup`` does, stays ignored.

A signal that comes while a turn runs stops the turn first, so that Hachi saves what the turn
has and what it cost (BB-560).

One request can arrive more than once: zsh sends SIGHUP twice when its window closes (BB-547),
and a process manager passes Ctrl+C on and sends SIGTERM right behind it (BB-551).
"""

from __future__ import annotations

import os
import signal
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from types import FrameType

_STOPS = ("SIGINT", "SIGTERM", "SIGHUP")
# What a signal does unless somebody chose something else. Python has its own way for Ctrl+C.
_DEFAULTS = (signal.SIG_DFL, signal.default_int_handler)
_Handler = Callable[[int, FrameType | None], object] | int | None
# A stop signal that comes later than this after the first one isn't a repeat of it.
_REPEAT_SECONDS = 3.0


def stop_as_with_ctrl_c() -> None:
    """Raise ``KeyboardInterrupt`` in the main thread when a signal asks Hachi to stop.

    This is for a command that Ctrl+C ends.
    """
    for name in _STOPS:
        _handle(name, _interrupt)


def _interrupt(_number: int, frame: FrameType | None) -> None:
    is_ending = _is_ending(frame)
    ignore_repeats()
    if not is_ending:
        raise KeyboardInterrupt


def _is_ending(frame: FrameType | None) -> bool:
    """Return whether the signal came just as :func:`ignore_repeats` began.

    A command calls it as the first step of its end. ``KeyboardInterrupt`` would skip the rest,
    which saves the sessions (BB-1130).
    """
    while frame is not None:
        if frame.f_code is ignore_repeats.__code__:
            return True
        frame = frame.f_back
    return False


@dataclass(slots=True)
class PendingStop:
    """Whether a stop signal came while Hachi was finishing something.

    Attributes:
        is_requested: True once a signal came.
    """

    is_requested: bool = False


@contextmanager
def finish_first(
    stop_turn: Callable[[], None] = lambda: None, stop: PendingStop | None = None
) -> Iterator[PendingStop]:
    """Let the block finish when a signal asks Hachi to stop, instead of breaking it off.

    The caller looks at the result after the block, and leaves if a stop is requested. A block
    that raises gives no result, so a caller that goes on after an error passes its own *stop*,
    or uses :func:`finish_turn_first` (BB-588).

    Args:
        stop_turn: Called when a signal comes, to make the block end soon. It runs between two
            steps of the block, so it must not wait for a lock that the block can hold.
        stop: Where to note the request, instead of in a new object.
    """
    pending = PendingStop() if stop is None else stop
    before: dict[int, _Handler] = {}

    def _note(_number: int, _frame: FrameType | None) -> None:
        ignore_repeats()
        pending.is_requested = True
        stop_turn()

    for name in _STOPS:
        number = getattr(signal, name, None)
        if number is not None and _is_replaceable(number):
            before[number] = signal.signal(number, _note)
    try:
        yield pending
    finally:
        for number, handler in before.items():
            if signal.getsignal(number) is _note:
                signal.signal(number, handler)


@contextmanager
def finish_turn_first(stop_turn: Callable[[], None]) -> Iterator[None]:
    """Run a turn as :func:`finish_first` does, and then end the command if a signal came.

    Args:
        stop_turn: Called when a signal comes, as in :func:`finish_first`.

    Raises:
        KeyboardInterrupt: A signal came, whether the turn has an answer or failed.
    """
    stop = PendingStop()
    try:
        with finish_first(stop_turn, stop):
            yield
    finally:
        if stop.is_requested:
            raise KeyboardInterrupt


def ignore_repeats() -> None:
    """Let Hachi end its sessions: for a few seconds from now, no stop signal does anything.

    A signal after that ends the process at once, because somebody doesn't want to wait.
    """
    begun = time.monotonic()

    def _insist(number: int, _frame: FrameType | None) -> None:
        if time.monotonic() - begun > _REPEAT_SECONDS:
            os._exit(128 + number)

    for name in _STOPS:
        number = getattr(signal, name, None)
        if number is not None and signal.getsignal(number) is not signal.SIG_IGN:
            signal.signal(number, _insist)


def leave_with_the_terminal(end_sessions: Callable[[], None]) -> None:
    """Call *end_sessions* and leave at once when the terminal closes.

    This is for a program that draws on the whole terminal. Textual's own way out waits for the
    thread that draws, and that thread ends with the terminal.
    """

    def _leave(number: int, _frame: FrameType | None) -> None:
        ignore_repeats()
        try:
            end_sessions()
        finally:
            os._exit(128 + number)

    _handle("SIGHUP", _leave)


def _handle(name: str, handler: Callable[[int, FrameType | None], None]) -> None:
    number = getattr(signal, name, None)  # Windows has no SIGHUP.
    if number is not None and _is_replaceable(number):
        signal.signal(number, handler)


def _is_replaceable(number: int) -> bool:
    """Return whether nobody outside this module chose what the signal does."""
    handler = signal.getsignal(number)
    return handler in _DEFAULTS or handler is _interrupt
