"""A command runs no longer than the tool call that started it, and as long as it may.

Each command is a real process with a child that writes to a file until it ends.
"""

from __future__ import annotations

import sys
import threading
import time
from collections.abc import Callable, Iterator
from pathlib import Path

import pytest

from hachi.core.agent import ExecutionLoop, SubAgentMemory, ToolRegistry
from hachi.core.llm import LLMResponse, Message, TokenUsage, ToolCall
from hachi.core.security import (
    InteractivePermissionGate,
    PermissionDecision,
    PermissionGate,
    generate_permissions_og,
)
from hachi.tools.os_tools import register_os_tools

_PROGRAM = """
import subprocess, sys, time
seconds = float(sys.argv[1])
if len(sys.argv) == 2:
    subprocess.run([sys.executable, __file__, sys.argv[1], "child"])
    print("the child is done")
else:
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        open("beats.txt", "a").write("x")
        time.sleep(0.02)
"""


class _AsksForACommand:
    """A model that asks for one command, and then repeats what came back."""

    model = "fake"

    def __init__(self, tool: str, seconds: float) -> None:
        command = f'"{sys.executable}" program.py {seconds}'
        self._call = ToolCall(
            id="1",
            name=tool,
            input={"script" if tool == "run_shell_script" else "command": command},
        )

    def generate_stream(self, messages: list[Message], **_: object) -> Iterator[str]:
        results = [str(m.content) for m in messages if "tool_result" in str(m.content)]
        text = results[-1] if results else "I run it."
        yield text
        calls = [] if results else [self._call]
        return LLMResponse(content=text, tool_calls=calls, usage=TokenUsage())


class _Desk:
    """A folder with the program, and a loop that may run it there."""

    def __init__(self, folder: Path) -> None:
        self._beats = folder / "beats.txt"
        (folder / "program.py").write_text(_PROGRAM, encoding="utf-8")
        rules = folder.parent / "device-permissions.og"
        rules.write_text(
            generate_permissions_og("guided", custom_paths=[str(folder)]), encoding="utf-8"
        )

        def _approve(_request: object) -> PermissionDecision:
            return PermissionDecision(action="approve")

        self.registry = ToolRegistry()
        gate = InteractivePermissionGate(PermissionGate(rules), approval_handler=_approve)
        register_os_tools(self.registry, gate)

    def loop(self, tool: str, seconds: float, **limits: float) -> ExecutionLoop:
        """Return a loop whose model asks *tool* for a command that takes *seconds*."""
        model = _AsksForACommand(tool, seconds)
        loop = ExecutionLoop(model, self.registry, SubAgentMemory(), **limits)
        loop.add_user_message("go")
        return loop

    def wait_for_the_command(self) -> None:
        self._wait(lambda: self._size() > 0, "the command didn't start")

    def wait_for_its_end(self) -> None:
        """Wait until nothing writes to the file any more."""

        def _is_quiet() -> bool:
            before = self._size()
            time.sleep(0.5)
            return self._size() == before

        self._wait(_is_quiet, "the command still runs")

    def _size(self) -> int:
        return self._beats.stat().st_size if self._beats.exists() else 0

    @staticmethod
    def _wait(condition: Callable[[], bool], problem: str) -> None:
        deadline = time.monotonic() + 10
        while not condition():
            assert time.monotonic() < deadline, problem
            time.sleep(0.02)


@pytest.fixture
def desk(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> _Desk:
    folder = tmp_path / "Desktop"
    folder.mkdir()
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    monkeypatch.chdir(folder)
    return _Desk(folder)


@pytest.mark.parametrize("tool", ["run_terminal_command", "run_shell_script"])
def test_a_stop_ends_the_command_too(desk: _Desk, tool: str) -> None:
    """BB-640: the chat said that it was cancelled, and the command ran on for minutes."""
    loop = desk.loop(tool, seconds=30)
    turn = threading.Thread(target=loop.run)
    turn.start()
    desk.wait_for_the_command()

    loop.cancel()
    turn.join(timeout=10)

    assert not turn.is_alive()
    desk.wait_for_its_end()


def test_the_end_of_the_turns_time_ends_the_command_too(desk: _Desk) -> None:
    loop = desk.loop("run_terminal_command", seconds=30, max_wall_seconds=3.0)
    loop.run()

    desk.wait_for_its_end()


def test_a_command_may_take_longer_than_other_tools(desk: _Desk) -> None:
    """BB-641: a ``timeout`` of more than two minutes in the permissions had no effect."""
    loop = desk.loop("run_terminal_command", seconds=1.5)
    loop.per_tool_timeout_seconds = 0.5

    assert "the child is done" in loop.run()
