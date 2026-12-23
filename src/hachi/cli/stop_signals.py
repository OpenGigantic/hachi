"""Let a service manager, or a terminal that closes, stop Hachi in order.

systemd, launchd, Docker, and ``timeout`` send SIGTERM, and a terminal that closes sends SIGHUP.
Without a handler, both end the process before any ``finally`` runs (BB-539). A signal that the
caller chose to ignore, as ``nohup`` does, stays ignored.
"""

from __future__ import annotations

import os
import signal
from collections.abc import Callable
from types import FrameType


def stop_as_with_ctrl_c() -> None:
    """Raise ``KeyboardInterrupt`` in the main thread when a signal asks Hachi to stop."""
    for name in ("SIGTERM", "SIGHUP"):
        _handle(name, signal.default_int_handler)


def leave_with_the_terminal(end_sessions: Callable[[], None]) -> None:
    """Call *end_sessions* and leave at once when the terminal closes.

    This is for a program that draws on the whole terminal. Textual's own way out waits for the
    thread that draws, and that thread ends with the terminal.
    """

    def _leave(number: int, _frame: FrameType | None) -> None:
        try:
            end_sessions()
        finally:
            os._exit(128 + number)

    _handle("SIGHUP", _leave)


def _handle(name: str, handler: Callable[[int, FrameType | None], None]) -> None:
    number = getattr(signal, name, None)  # Windows has no SIGHUP.
    if number is not None and signal.getsignal(number) is signal.SIG_DFL:
        signal.signal(number, handler)
