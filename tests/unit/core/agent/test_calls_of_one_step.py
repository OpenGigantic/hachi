"""Several tool calls in one step: which wait for each other, and which don't (BB-518)."""

from __future__ import annotations

import concurrent.futures
import json
import threading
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

    def __init__(
        self, calls: Sequence[tuple[str, dict[str, str]]], *, separate: bool = True
    ) -> None:
        self._calls = [
            ToolCall(id=f"call-{number}" if separate else "call", name=name, input=arguments)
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


class _RightAway(concurrent.futures.Executor):
    """Threads that are always faster than the turn."""

    def submit(
        self, fn: Callable[..., Any], /, *args: Any, **kwargs: Any
    ) -> concurrent.futures.Future[Any]:
        future: concurrent.futures.Future[Any] = concurrent.futures.Future()
        future.set_result(fn(*args, **kwargs))
        return future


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

    copied = threading.Event()

    def _slow_at_first(command: str) -> str:
        if command.startswith("mkdir"):
            copied.wait(0.2)  # Without the order, the copy is done before this ends.
        arguments = {"command": command, "cwd": str(desk)}
        answer = tools.execute(ToolCall(id="1", name="run_terminal_command", input=arguments))
        if command.startswith("cp"):
            copied.set()
        return str(answer)

    registry = ToolRegistry()
    _register(registry, "run_terminal_command", _slow_at_first)
    calls = [
        ("run_terminal_command", {"command": command})
        for command in ("mkdir box", "cp note.txt box")
    ]

    assert _loop(_OneStep(calls), registry).run() == "done"

    assert (desk / "box" / "note.txt").read_text(encoding="utf-8") == "text"


def test_calls_that_use_the_files_run_in_their_order() -> None:
    names = ["write_file", "edit_file", "run_terminal_command", "read_file", "run_shell_script"]
    names += ["find_files", "write_word_document", "write_excel_workbook"]
    registry = ToolRegistry()
    events: list[str] = []
    overtaken = threading.Event()

    def _record(name: str) -> Callable[..., str]:
        def _action() -> str:
            if events and events[-1].endswith("starts"):
                overtaken.set()
            events.append(f"{name} starts")
            overtaken.wait(0.05)  # Time for another call to start too early.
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
    loop._tool_pool = _RightAway()

    loop.run()

    assert ran == ["first"]


def test_calls_with_the_same_id_all_run_and_answer() -> None:
    """BB-529: the turn waited out the time limit, and one of the calls never ran."""
    registry = ToolRegistry()
    ran: list[str] = []
    for name in ("read_file", "write_file", "run_terminal_command"):
        _register(registry, name, lambda name=name: ran.append(name) or f"{name} is done")
    names = ["read_file", "write_file", "run_terminal_command"]
    model = _OneStep([(name, {}) for name in names], separate=False)
    loop = _loop(model, registry)
    loop.per_tool_timeout_seconds = 2.0

    loop.run()

    assert ran == names
    assert [name for name in names if f"{name} is done" not in model.seen] == []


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
