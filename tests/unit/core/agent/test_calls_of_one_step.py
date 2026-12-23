"""Several tool calls in one step: which wait for each other, and which don't (BB-518)."""

from __future__ import annotations

import json
import threading
import time
from collections.abc import Callable, Generator, Sequence
from pathlib import Path
from typing import Any

import pytest

from hachi.core.agent import ExecutionLoop, SuspendWorkflow, ToolRegistry
from hachi.core.llm import BaseLLMClient, LLMResponse, Message, TokenUsage, ToolCall
from hachi.core.memory import MemoryManager
from hachi.core.security import PermissionGate, generate_permissions_og
from hachi.tools.os_tools import register_os_tools


class _OneStep(BaseLLMClient):
    """A model that asks for some tool calls at once, and then answers."""

    model = "fake-model"

    def __init__(self, calls: Sequence[tuple[str, dict[str, str]]]) -> None:
        self._calls = [
            ToolCall(id=f"call-{number}", name=name, input=arguments)
            for number, (name, arguments) in enumerate(calls)
        ]
        self.seen = ""

    def generate(self, messages: list[Message], **_kwargs: Any) -> LLMResponse:
        calls, self._calls = self._calls, []
        self.seen = json.dumps([message.content for message in messages])
        return LLMResponse(content="" if calls else "done", tool_calls=calls, usage=TokenUsage())

    def generate_stream(self, **kwargs: Any) -> Generator[str, None, LLMResponse]:
        yield from ()
        return self.generate(**kwargs)


def _loop(model: _OneStep, registry: ToolRegistry) -> ExecutionLoop:
    loop = ExecutionLoop(model, registry, MemoryManager(), base_system_prompt="Be brief.")
    loop.add_user_message("Do it.")
    return loop


def _register(registry: ToolRegistry, name: str, action: Callable[..., str]) -> None:
    schema = {"type": "object", "properties": {}}
    registry.register({"name": name, "description": name, "input_schema": schema}, action)


def test_a_command_finds_what_the_one_before_it_made(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The copy overtook the slower command, and made a file with the folder's name."""
    monkeypatch.setenv("HOME", str(tmp_path))
    desk = tmp_path / "Desktop"
    desk.mkdir()
    (desk / "note.txt").write_text("text", encoding="utf-8")
    rules = tmp_path / "device-permissions.og"
    rules.write_text(generate_permissions_og("guided", custom_paths=[str(desk)]), encoding="utf-8")
    tools = ToolRegistry()
    register_os_tools(tools, PermissionGate(rules))

    def _slow_at_first(command: str) -> str:
        if command.startswith("mkdir"):
            time.sleep(0.2)
        arguments = {"command": command, "cwd": str(desk)}
        return str(tools.execute(ToolCall(id="1", name="run_terminal_command", input=arguments)))

    registry = ToolRegistry()
    _register(registry, "run_terminal_command", _slow_at_first)
    calls = [
        ("run_terminal_command", {"command": command})
        for command in ("mkdir box", "cp note.txt box")
    ]

    assert _loop(_OneStep(calls), registry).run() == "done"

    assert (desk / "box" / "note.txt").read_text(encoding="utf-8") == "text"


def test_calls_that_use_the_files_run_in_their_order() -> None:
    names = ["write_file", "run_terminal_command", "read_file", "run_shell_script", "find_files"]
    registry = ToolRegistry()
    events: list[str] = []

    def _record(name: str) -> Callable[..., str]:
        def _action() -> str:
            events.append(f"{name} starts")
            time.sleep(0.02)
            events.append(f"{name} ends")
            return name

        return _action

    for name in names:
        _register(registry, name, _record(name))

    _loop(_OneStep([(name, {}) for name in names]), registry).run()

    assert events == [f"{name} {event}" for name in names for event in ("starts", "ends")]


def test_other_calls_still_run_at_the_same_time() -> None:
    registry = ToolRegistry()
    together = threading.Barrier(3, timeout=5)

    def _meet() -> str:
        together.wait()
        return "met"

    for name in ("web_search", "extract_url", "run_terminal_command"):
        _register(registry, name, _meet)
    model = _OneStep([(name, {}) for name in ("web_search", "extract_url", "run_terminal_command")])

    _loop(model, registry).run()

    assert model.seen.count('"met"') == 3


def test_a_command_that_waits_does_not_run_after_a_stop() -> None:
    registry = ToolRegistry()
    ran: list[str] = []

    def _first() -> str:
        ran.append("first")
        loop.cancel()
        return "first"

    _register(registry, "write_file", _first)
    _register(registry, "run_terminal_command", lambda: ran.append("second") or "second")
    loop = _loop(_OneStep([("write_file", {}), ("run_terminal_command", {})]), registry)

    loop.run()

    assert ran == ["first"]


def test_a_command_that_waits_does_not_run_after_a_suspension() -> None:
    registry = ToolRegistry()
    ran: list[str] = []

    def _suspend() -> str:
        raise SuspendWorkflow("later")

    _register(registry, "write_file", lambda: ran.append("first") or "first")
    _register(registry, "core_suspend_workflow", _suspend)
    _register(registry, "run_terminal_command", lambda: ran.append("second") or "second")
    names = ["write_file", "core_suspend_workflow", "run_terminal_command"]

    _loop(_OneStep([(name, {}) for name in names]), registry).run()

    assert ran == ["first"]
