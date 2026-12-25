"""BB-782: a call with a wrong argument is answered with the arguments that the tool takes."""

from __future__ import annotations

from typing import Any

import pytest

from hachi.core.agent import ToolRegistry
from hachi.core.llm import ToolCall
from hachi.core.security import ToolAccess

_SCHEMA = {
    "name": "run_shell_script",
    "description": "Run a script.",
    "input_schema": {
        "type": "object",
        "properties": {"script": {"type": "string"}, "cwd": {"type": "string"}},
        "required": ["script"],
    },
}


def _registry() -> ToolRegistry:
    def _make_guarded() -> Any:
        def guarded(script: str, cwd: str = "") -> str:
            return f"ran {script}" if script != "bad" else str(len(None))  # type: ignore[arg-type]

        return guarded

    registry = ToolRegistry()
    registry.register(_SCHEMA, _make_guarded())
    return registry


@pytest.mark.parametrize(
    ("arguments", "mistake"),
    [
        ({"command": "ls"}, "run_shell_script has no argument 'command'."),
        ({"script": "ls", "a": 1, "b": 2}, "run_shell_script has no arguments 'a' and 'b'."),
        ({"cwd": "/"}, "run_shell_script needs the argument 'script'."),
    ],
)
def test_a_wrong_argument_is_named_with_the_right_ones(
    arguments: dict[str, Any], mistake: str
) -> None:
    with pytest.raises(TypeError) as caught:
        _registry().execute(ToolCall(id="1", name="run_shell_script", input=arguments))

    assert str(caught.value) == f"{mistake} It takes: script (required), cwd."


def test_a_mistake_inside_a_tool_is_not_taken_for_a_wrong_argument() -> None:
    with pytest.raises(TypeError, match="has no len"):
        _registry().execute(ToolCall(id="1", name="run_shell_script", input={"script": "bad"}))


def _run_limited(**arguments: Any) -> Any:
    """Call a tool whose arguments aren't texts, and return what reached it."""
    registry = ToolRegistry()
    kinds = {"limit": "integer", "ratio": "number", "everything": "boolean", "name": "string"}
    properties = {name: {"type": kind} for name, kind in kinds.items()}
    schema = {"name": "search", "input_schema": {"type": "object", "properties": properties}}
    registry.register(schema, lambda **received: received)
    return registry.execute(ToolCall(id="1", name="search", input=arguments))


def test_the_text_of_a_value_counts_as_the_value() -> None:
    received = _run_limited(limit="1500", ratio="0.5", everything="true", name="12")

    assert received == {"limit": 1500, "ratio": 0.5, "everything": True, "name": "12"}


@pytest.mark.parametrize(("sent", "text"), [({"id": "é"}, '{"id": "é"}'), (["user"], "user")])
def test_what_a_model_sends_for_a_text_becomes_one(sent: object, text: str) -> None:
    assert _run_limited(name=sent) == {"name": text}


@pytest.mark.parametrize(
    "arguments",
    [
        {"limit": "abc"},
        {"limit": "1.5"},
        {"everything": "yes"},
        {"name": ["a", "b"]},
        {"name": True},
        {"name": 42},
    ],
)
def test_a_text_that_is_no_such_value_is_refused(arguments: dict[str, Any]) -> None:
    with pytest.raises((TypeError, ValueError)):
        _run_limited(**arguments)


def test_a_tier_that_refuses_a_tool_does_not_ask_for_better_arguments() -> None:
    registry = ToolRegistry(ToolAccess("sandbox"))
    registry.register(_SCHEMA, lambda script: script)

    answer = registry.execute(ToolCall(id="1", name="run_shell_script", input={"command": "ls"}))

    assert "Permission Denied" in answer
