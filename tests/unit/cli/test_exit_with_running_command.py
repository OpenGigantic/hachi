"""BB-436: Hachi says why the terminal stays busy when a command outlives the TUI."""

from __future__ import annotations

import threading
from unittest.mock import MagicMock

import pytest

from hachi.cli import launch
from hachi.core.agent import ExecutionLoop, ToolRegistry


def test_a_command_that_still_runs_is_explained(capsys: pytest.CaptureFixture[str]) -> None:
    finish = threading.Event()
    loop = ExecutionLoop(MagicMock(), ToolRegistry(), MagicMock())
    loop._tool_pool.submit(finish.wait)
    try:
        launch._say_what_still_runs()
    finally:
        finish.set()
        loop.shutdown()

    shown = " ".join(capsys.readouterr().out.split())
    assert shown == "A command is still running. Hachi closes when it has finished."


def test_nothing_is_said_when_every_command_has_finished(
    capsys: pytest.CaptureFixture[str],
) -> None:
    launch._say_what_still_runs()

    assert capsys.readouterr().out == ""
