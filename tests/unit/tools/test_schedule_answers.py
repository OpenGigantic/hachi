"""What the schedule tool tells the model about a new schedule (BB-487)."""

from __future__ import annotations

import json
from typing import TYPE_CHECKING

import pytest

from hachi.core.agent import ToolRegistry
from hachi.core.llm import ToolCall
from hachi.jobs.scheduler import Scheduler, ScheduleStore
from hachi.tools.schedule_tools import register_schedule_tools

if TYPE_CHECKING:
    from pathlib import Path


@pytest.mark.parametrize(
    ("deliver_to", "place"), [("chat", "conversation of its own"), ("log", "hachi schedule show")]
)
def test_the_answer_says_when_a_schedule_runs_and_where_its_result_is(
    tmp_path: Path, deliver_to: str, place: str
) -> None:
    registry = ToolRegistry()
    register_schedule_tools(registry, Scheduler(ScheduleStore(tmp_path / "schedules.json")))
    details = {"name": "stretch", "task": "Say it.", "kind": "interval", "interval_seconds": 60}
    call = ToolCall(id="1", name="create_schedule", input={**details, "deliver_to": deliver_to})

    answer = json.loads(str(registry.execute(call)))

    assert answer["status"] == "scheduled"
    assert "only while Hachi is open" in answer["note"]
    assert "hachi daemon install" in answer["note"]
    assert place in answer["note"]
