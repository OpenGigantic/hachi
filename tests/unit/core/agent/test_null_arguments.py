"""Models that send null for an argument they don't need."""

from __future__ import annotations

from typing import Any

import pytest

from hachi.core.agent import ToolRegistry
from hachi.core.llm import ToolCall
from hachi.core.security import PermissionGate, generate_permissions_og
from hachi.tools.file_search import register_file_search
from hachi.tools.os_tools import register_os_tools


def _registry(properties: dict[str, Any], required: list[str]) -> ToolRegistry:
    registry = ToolRegistry()
    schema = {
        "name": "note",
        "description": "Save a note.",
        "input_schema": {"type": "object", "properties": properties, "required": required},
    }
    registry.register(schema, lambda **arguments: arguments)
    return registry


def _call(registry: ToolRegistry, tool: str, arguments: dict[str, object]) -> Any:
    return registry.execute(ToolCall(id="1", name=tool, input=arguments))


@pytest.mark.parametrize(
    ("tool", "arguments"),
    [
        ("run_terminal_command", {"command": "ls", "cwd": None}),
        ("run_shell_script", {"script": "ls", "cwd": None}),
        ("find_files", {"words": "hello", "name": None, "folder": None}),
    ],
)
def test_a_null_means_that_the_argument_is_left_out(
    tmp_path: Any, tool: str, arguments: dict[str, object]
) -> None:
    """BB-527: the model read "'NoneType' object has no attribute 'strip'"."""
    rules = tmp_path / "device-permissions.og"
    text = generate_permissions_og("guided", custom_paths=[str(tmp_path)])
    rules.write_text(text, encoding="utf-8")
    registry = ToolRegistry()
    register_os_tools(registry, PermissionGate(rules))
    register_file_search(registry, PermissionGate(rules))
    without = {name: value for name, value in arguments.items() if value is not None}

    assert _call(registry, tool, arguments) == _call(registry, tool, without)


@pytest.mark.parametrize(
    "kind",
    [
        {"type": ["string", "null"]},
        {"anyOf": [{"type": "string"}, {"type": "null"}]},
        {"oneOf": [{"type": "string"}, {"type": "null"}]},
        {"enum": ["a", None]},
        {},
    ],
)
def test_a_null_that_the_tool_asks_for_reaches_it(kind: dict[str, Any]) -> None:
    registry = _registry({"tag": kind}, [])

    assert _call(registry, "note", {"tag": None}) == {"tag": None}


@pytest.mark.parametrize(
    "kind",
    [
        {"type": ["string", "integer"]},
        {"anyOf": [{"type": "string"}, {"type": "integer"}]},
        {"oneOf": [{"type": "string"}, {"type": "integer"}]},
        {"enum": ["a", "b"]},
    ],
)
def test_a_null_that_the_tool_does_not_allow_is_left_out(kind: dict[str, Any]) -> None:
    registry = _registry({"tag": kind}, [])

    assert _call(registry, "note", {"tag": None}) == {}


def test_other_empty_values_reach_the_tool() -> None:
    kinds = {name: {"type": "string"} for name in ("text", "tag")}
    registry = _registry(kinds, ["text"])

    assert _call(registry, "note", {"text": "", "tag": None, "count": 0}) == {
        "text": "",
        "count": 0,
    }


def test_a_required_argument_that_is_null_is_named() -> None:
    registry = ToolRegistry()
    schema = {
        "name": "note",
        "input_schema": {"properties": {"text": {"type": "string"}}, "required": ["text"]},
    }

    def _note(text: str) -> str:
        return text

    registry.register(schema, _note)

    with pytest.raises(TypeError, match="'text'"):
        _call(registry, "note", {"text": None})
