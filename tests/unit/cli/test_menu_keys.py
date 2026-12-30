"""BB-982: an arrow key was lost if the program had to wait for the processor."""

from __future__ import annotations

import io
import itertools
import os
import sys
from types import SimpleNamespace

import pytest
from rich.console import Console

from hachi.cli.wizard import SelectOption, _menu, select_option

_OPTIONS = [SelectOption("a", "Alpha"), SelectOption("b", "Beta"), SelectOption("c", "Gamma")]


@pytest.mark.skipif(sys.platform == "win32", reason="Windows sends no escape sequences")
@pytest.mark.parametrize(
    ("keys", "picked"),
    [
        (b"\x1b[B\x1b[B\r", "c"),
        (b"\x1bOB\r", "b"),
        (b"\x1b[B\x1b[B\x1b[1;5A\r", "c"),
    ],
)
def test_a_key_that_is_there_is_read_after_a_wait(
    monkeypatch: pytest.MonkeyPatch, keys: bytes, picked: str
) -> None:
    """The time for the rest of a key was over before the first look at the terminal."""
    import pty

    master, slave = pty.openpty()
    clock = itertools.count(0.0, 0.06)
    monkeypatch.setattr(_menu, "time", SimpleNamespace(monotonic=lambda: next(clock)))
    monkeypatch.setattr(_menu, "_stdin_fd", lambda: slave)
    monkeypatch.setattr(sys, "stdout", io.StringIO())
    os.write(master, keys)
    try:
        value = select_option(
            Console(file=io.StringIO()), "Pick one", _OPTIONS, interactive_arrows=True
        )
    finally:
        os.close(master)
        os.close(slave)

    assert value == picked
