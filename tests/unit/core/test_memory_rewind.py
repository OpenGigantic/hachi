"""MemoryManager cuts its history back to just before one of the user's turns."""

from __future__ import annotations

from typing import Any
from unittest.mock import MagicMock

import pytest

from hachi.core.errors import RewindError
from hachi.core.llm import LLMResponse, Message
from hachi.core.memory import MemoryManager


class _HeldJobQueue:
    """Job queue double that keeps jobs until the test runs them."""

    def __init__(self) -> None:
        self.jobs: list[Any] = []

    def enqueue(self, job: Any) -> None:
        self.jobs.append(job)

    def run_all(self) -> None:
        jobs, self.jobs = self.jobs, []
        for job in jobs:
            job.func(*job.args)


def _say(memory: MemoryManager, *texts: str) -> list[Message]:
    """Add alternating user and assistant messages; return the user messages."""
    users: list[Message] = []
    for index, text in enumerate(texts):
        message = Message(role="user" if index % 2 == 0 else "assistant", content=text)
        memory.add_message(message)
        if message.role == "user":
            users.append(message)
    return users


def _texts(memory: MemoryManager) -> list[str]:
    return [m.content if isinstance(m.content, str) else "<blocks>" for m in memory.history]


def _compacting_memory() -> tuple[MemoryManager, _HeldJobQueue]:
    """Return memory whose sliding window compacts after six messages, summary held."""
    queue = _HeldJobQueue()
    llm = MagicMock()
    llm.generate.return_value = LLMResponse(
        content="Summary of the dropped turns.", tool_calls=[], stop_reason="end_turn", usage={}
    )
    return MemoryManager(max_active_messages=6, job_queue=queue, llm_client=llm), queue


def test_rewind_keeps_only_what_came_before_the_turn() -> None:
    memory = MemoryManager()
    _say(memory, "q1", "a1")
    checkpoint = memory.capture_turn_checkpoint()
    (q2,) = _say(memory, "q2", "a2")
    _say(memory, "q3", "a3")

    assert memory.check_rewind(q2) is True
    memory.rewind_to(q2, checkpoint)

    assert _texts(memory) == ["q1", "a1"]


def test_rewind_finds_the_exact_message_not_an_earlier_one_with_the_same_text() -> None:
    memory = MemoryManager()
    _say(memory, "yes", "first answer", "no", "second answer")
    checkpoint = memory.capture_turn_checkpoint()
    (second_yes,) = _say(memory, "yes", "third answer")

    memory.rewind_to(second_yes, checkpoint)

    assert _texts(memory) == ["yes", "first answer", "no", "second answer"]


def test_rewind_restores_the_skill_and_task_ledger_from_before_the_turn() -> None:
    memory = MemoryManager()
    memory.signal_skill_switch("research")
    _say(memory, "find laptops", "here are three")
    memory.complete_current_task("listed laptops")
    checkpoint = memory.capture_turn_checkpoint()
    (q2,) = _say(memory, "now book a flight", "booked")
    memory.signal_skill_switch("travel")
    memory.complete_current_task("booked a flight")

    memory.rewind_to(q2, checkpoint)

    assert memory.active_skill == "research"
    assert [r.summary for r in memory.task_ledger] == ["listed laptops"]
    # The skill switch the removed turn made no longer compacts the next turn.
    assert memory.apply_pending_compaction() is False
    # The last user query is the kept turn's again, as the next ledger entry shows.
    memory.complete_current_task("done")
    assert memory.task_ledger[-1].user_query == "find laptops"


def test_rewind_waits_for_a_summary_in_progress_that_would_cover_removed_turns() -> None:
    memory, _queue = _compacting_memory()
    checkpoint = memory.capture_turn_checkpoint()
    (q1,) = _say(memory, "q1", "a1")
    _say(memory, "q2", "a2", "q3", "a3", "q4")  # compacts; summary still running
    before = _texts(memory)

    with pytest.raises(RewindError) as raised:
        memory.check_rewind(q1)
    with pytest.raises(RewindError):
        memory.rewind_to(q1, checkpoint)

    assert raised.value.code == "memory_busy"
    assert raised.value.http_status == 409
    assert _texts(memory) == before


def test_rewind_after_the_summary_checkpoint_is_allowed_while_it_runs() -> None:
    memory, _queue = _compacting_memory()
    _say(memory, "q1", "a1", "q2", "a2", "q3", "a3")
    checkpoint = memory.capture_turn_checkpoint()
    (q4,) = _say(memory, "q4", "a4")  # compacts; summary still running
    placeholder = memory.history[2].content

    assert memory.check_rewind(q4) is True
    memory.rewind_to(q4, checkpoint)

    assert memory.history[2].content == placeholder
    assert _texts(memory)[-2:] == ["q3", "a3"]


def test_a_turn_the_summary_still_covers_waits_until_it_finishes() -> None:
    memory, _queue = _compacting_memory()
    _say(memory, "q1", "a1")
    (q2,) = _say(memory, "q2", "a2")
    _say(memory, "q3", "a3", "q4")  # q2 is compacted away; summary still running

    with pytest.raises(RewindError) as raised:
        memory.check_rewind(q2)

    assert raised.value.code == "memory_busy"


def test_a_compacted_turn_is_rewound_by_rebuilding_from_earlier_turns() -> None:
    memory, queue = _compacting_memory()
    _say(memory, "q1", "a1")
    checkpoint = memory.capture_turn_checkpoint()
    (q2,) = _say(memory, "q2", "a2")
    _say(memory, "q3", "a3", "q4")
    queue.run_all()  # the summary finishes and lands in the checkpoint
    earlier = [Message(role="user", content="q1"), Message(role="assistant", content="a1")]

    assert memory.check_rewind(q2) is False
    memory.rewind_to(q2, checkpoint, earlier=earlier)

    # The summary described removed turns, so it goes too.
    assert _texts(memory) == ["q1", "a1"]


def test_rewind_refuses_to_empty_history_when_the_turn_is_gone_and_no_rebuild_is_given() -> None:
    memory, queue = _compacting_memory()
    _say(memory, "q1", "a1")
    checkpoint = memory.capture_turn_checkpoint()
    (q2,) = _say(memory, "q2", "a2")
    _say(memory, "q3", "a3", "q4")
    queue.run_all()
    before = _texts(memory)

    with pytest.raises(RewindError):
        memory.rewind_to(q2, checkpoint)

    assert _texts(memory) == before


def test_a_turn_whose_own_steps_were_summed_up_is_rewound_by_rebuilding() -> None:
    """Its message stays, below a checkpoint that lists what the turn itself did."""
    memory, queue = _compacting_memory()
    _say(memory, "q1", "a1")
    checkpoint = memory.capture_turn_checkpoint()
    (q2,) = _say(memory, "q2")
    for step in range(8):
        use = {"type": "tool_use", "id": f"t{step}", "name": "noop", "input": {}}
        result = {"type": "tool_result", "tool_use_id": f"t{step}", "content": "done"}
        memory.add_message(Message(role="assistant", content=[use]))
        memory.add_message(Message(role="user", content=[result]))
    queue.run_all()
    assert any(message is q2 for message in memory.history)

    assert memory.check_rewind(q2) is False
    memory.rewind_to(q2, checkpoint, earlier=[Message(role="user", content="q1")])

    assert _texts(memory) == ["q1"]
