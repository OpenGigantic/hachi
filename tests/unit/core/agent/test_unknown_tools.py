"""BB-844: a model that guesses the name of a tool learns the real one."""

from __future__ import annotations

import pytest

from hachi.core.agent import ToolRegistry
from hachi.core.llm import ToolCall

_TOOLS = {
    "core": ["read_file", "edit_file", "use_tools"],
    "schedule": ["create_schedule", "list_schedules", "delete_schedule"],
    "vision": ["view_image"],
}


def _call(name: str, tools: dict[str, list[str]]) -> str:
    registry = ToolRegistry()
    for group, names in tools.items():
        for each in names:
            schema = {"name": each, "description": "", "input_schema": {"type": "object"}}
            registry.register(schema, lambda: "done", group=group)
    return str(registry.execute(ToolCall(id="1", name=name, input={})))


@pytest.mark.parametrize("name", ["remove_schedules", "edit_schedule", "updateSchedule"])
def test_a_guessed_name_gets_the_tools_with_a_similar_one(name: str) -> None:
    answer = _call(name, _TOOLS)

    assert answer.startswith(f"Error: Tool '{name}' is not registered.")
    for tool in _TOOLS["schedule"]:
        assert tool in answer
    assert "use_tools with the group 'schedule'" in answer
    assert "view_image" not in answer


def test_tools_that_are_always_there_need_no_group() -> None:
    answer = _call("read_files", _TOOLS)

    assert "read_file, edit_file" in answer
    assert "use_tools" not in answer


def test_a_sub_agent_without_use_tools_is_not_sent_to_it() -> None:
    answer = _call("edit_schedule", {"schedule": _TOOLS["schedule"]})

    assert "list_schedules" in answer
    assert "use_tools" not in answer


def test_a_name_like_no_other_gets_no_advice() -> None:
    assert _call("ghost", _TOOLS) == "Error: Tool 'ghost' is not registered."
