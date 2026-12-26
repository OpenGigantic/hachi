"""A stop signal that comes just as the start is finished ends Hachi in order.

Each test runs the real command in a process of its own.
"""

from __future__ import annotations

import contextlib
import os
import subprocess
import sys
import threading

import pytest

from tests.integration.model_server import ModelServer, configure

if sys.platform == "win32":
    pytest.skip("Windows ends a process without a signal", allow_module_level=True)

import pty
import termios

# Hachi finishes its start before it stops, and then puts its usual handlers back. SIGHUP is the
# last one. The next signal comes at that moment, which a signal from outside rarely hits.
_STOP_ONCE_THE_START_IS_OVER = """
import signal
set_handler, seen = signal.signal, []

def set_and_stop(number, handler):
    before = set_handler(number, handler)
    if number == signal.SIGHUP:
        seen.append(handler)
        if seen.count(handler) == 2:
            signal.raise_signal(signal.SIGTERM)
    return before

signal.signal = set_and_stop
from hachi.cli.main import app
app()
"""


@pytest.mark.parametrize(
    "command",
    [["serve", "--no-frontend", "--port", "0"], ["gateway", "--runtime", "--port", "0"], ["run"]],
    ids=lambda command: command[0],
)
def test_a_signal_right_after_the_start_ends_hachi_in_order(
    command: list[str], decoy: ModelServer, chosen: ModelServer, monkeypatch: pytest.MonkeyPatch
) -> None:
    """BB-1092: Hachi skipped its end, and a service manager saw a failure (status 130)."""
    configure(chosen, "openai-compatible", "own-model")
    monkeypatch.setenv("HACHI_GATEWAY_API_TOKEN", "token-of-the-test")
    monkeypatch.setenv("TERM", "xterm-256color")
    terminal, theirs = pty.openpty()
    termios.tcsetwinsize(theirs, (40, 120))

    process = subprocess.Popen(
        [sys.executable, "-c", _STOP_ONCE_THE_START_IS_OVER, *command],
        stdin=theirs,
        stdout=theirs,
        stderr=theirs,
        start_new_session=True,
    )
    os.close(theirs)
    killer = threading.Timer(60, process.kill)
    killer.start()
    drawn = _read_to_the_end(terminal)  # A program can't end while its terminal is full.
    status = process.wait()
    killer.cancel()

    assert status == 0, drawn.decode(errors="replace")


def _read_to_the_end(terminal: int) -> bytes:
    """Return all that a program writes on its *terminal*, once the program has ended."""
    drawn = b""
    with contextlib.suppress(OSError):  # Linux says so when nobody has the terminal open.
        while part := os.read(terminal, 65536):
            drawn += part
    os.close(terminal)
    return drawn
