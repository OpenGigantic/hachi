"""BB-782: a call with a wrong argument is answered with the arguments that the tool takes."""

from __future__ import annotations

from typing import Any

import pytest

from hachi.core.agent import ToolRegistry
from hachi.core.llm import ToolCall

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
