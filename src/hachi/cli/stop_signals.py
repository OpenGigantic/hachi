"""Let a service manager, or a terminal that closes, stop Hachi in order.

systemd, launchd, Docker, and ``timeout`` send SIGTERM, and a terminal that closes sends SIGHUP.
Without a handler, both end the process before any ``finally`` runs (BB-539). A signal that the
caller chose to ignore, as ``nohup`` does, stays ignored.

One request can arrive more than once: zsh sends SIGHUP twice when its window closes (BB-547),
and a process manager passes Ctrl+C on and sends SIGTERM right behind it (BB-551).
"""

from __future__ import annotations

import os
import signal
import time
from collections.abc import Callable
from types import FrameType

_STOPS = ("SIGTERM", "SIGHUP")
# What a signal does unless somebody chose something else. Python has its own way for Ctrl+C.
_DEFAULTS = (signal.SIG_DFL, signal.default_int_handler)
# A stop signal that comes later than this after the first one isn't a repeat of it.
_REPEAT_SECONDS = 3.0


def stop_as_with_ctrl_c() -> None:
    """Raise ``KeyboardInterrupt`` in the main thread when a signal asks Hachi to stop.

    This is for a command that Ctrl+C ends.
    """

    def _interrupt(_number: int, _frame: FrameType | None) -> None:
        ignore_repeats()
        raise KeyboardInterrupt

    for name in ("SIGINT", *_STOPS):
        _handle(name, _interrupt)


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
    if number is not None and signal.getsignal(number) in _DEFAULTS:
        signal.signal(number, handler)
