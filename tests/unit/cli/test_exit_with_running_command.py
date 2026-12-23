"""BB-436: Hachi says why the terminal stays busy when a command outlives the TUI."""

from __future__ import annotations

import threading
from collections.abc import Callable
from unittest.mock import MagicMock

import pytest

from hachi.cli import launch
from hachi.core.agent import ExecutionLoop, ToolRegistry


@pytest.fixture
def new_threads() -> Callable[[], list[threading.Thread]]:
    """Return a function that lists the threads started by the test, not by earlier ones."""
    before = set(threading.enumerate())
    return lambda: [thread for thread in threading.enumerate() if thread not in before]


def test_a_command_that_still_runs_is_explained(
    capsys: pytest.CaptureFixture[str], new_threads: Callable[[], list[threading.Thread]]
) -> None:
    finish = threading.Event()
    loop = ExecutionLoop(MagicMock(), ToolRegistry(), MagicMock())
    loop._tool_pool.submit(finish.wait)
    try:
        launch._say_what_still_runs(new_threads())
    finally:
        finish.set()
        loop.shutdown()

    shown = " ".join(capsys.readouterr().out.split())
    assert shown == "A command is still running. Hachi closes when it has finished."


def test_nothing_is_said_when_every_command_has_finished(
    capsys: pytest.CaptureFixture[str], new_threads: Callable[[], list[threading.Thread]]
) -> None:
    loop = ExecutionLoop(MagicMock(), ToolRegistry(), MagicMock())
    loop._tool_pool.submit(int).result()
    started = new_threads()
    loop.shutdown(wait=False)
    launch._say_what_still_runs(started)

    assert len(started) == 1
    assert capsys.readouterr().out == ""
