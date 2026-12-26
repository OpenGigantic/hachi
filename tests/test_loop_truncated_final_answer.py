"""BB-114: a final answer cut off by the output-token limit must be flagged."""

from __future__ import annotations

import pytest

from hachi.core.agent import ExecutionLoop, SubAgentMemory, ToolRegistry
from hachi.core.llm import BaseLLMClient, LLMResponse, Message

PARTIAL = "Here are the 5 steps: 1) back up 2) stop the serv"


class _Scripted(BaseLLMClient):
    model = "fake"
    max_tokens = 4096

    def __init__(self, response: LLMResponse) -> None:
        self.response = response

    def generate(self, messages, system_prompt=None, tools=None, dynamic_system=None):  # type: ignore[no-untyped-def]
        return self.response


def _run(stop_reason: str) -> tuple[str, SubAgentMemory]:
    mem = SubAgentMemory()
    mem.add_message(Message(role="user", content="steps?"))
    loop = ExecutionLoop(
        _Scripted(LLMResponse(content=PARTIAL, stop_reason=stop_reason)), ToolRegistry(), mem
    )
    out = loop.run()
    loop.shutdown()
    return out, mem


@pytest.mark.parametrize("reason", ["max_tokens", "length"])
def test_truncated_final_answer_is_flagged(reason: str) -> None:
    out, mem = _run(reason)
    assert out.startswith(PARTIAL)
    assert "[Response truncated" in out
    # The loop's stored assistant message stays the model's real output.
    assert mem.history[-1].content == [{"type": "text", "text": PARTIAL}]


def test_complete_final_answer_is_unchanged() -> None:
    out, _ = _run("end_turn")
    assert out == PARTIAL


class _NoRoomAtFirst(BaseLLMClient):
    """A model that thinks until the output limit ends its call, *times* times."""

    model = "fake"
    max_tokens = 4096

    def __init__(self, times: int) -> None:
        self.times = times
        self.prompts: list[str] = []

    def generate(self, messages, system_prompt=None, tools=None, dynamic_system=None):  # type: ignore[no-untyped-def]
        self.prompts.append(f"{system_prompt}\n{dynamic_system or ''}")
        if len(self.prompts) <= self.times:
            return LLMResponse(content="", stop_reason="length")
        return LLMResponse(content="Done.", stop_reason="stop")


def _ask(client: _NoRoomAtFirst, steps: int = 5) -> tuple[str, SubAgentMemory]:
    memory = SubAgentMemory()
    memory.add_message(Message(role="user", content="Split the table."))
    loop = ExecutionLoop(client, ToolRegistry(), memory)
    try:
        return loop.run(max_iterations=steps), memory
    finally:
        loop.shutdown()


def test_thinking_that_left_no_room_gets_another_try() -> None:
    """BB-831: sarvam-105b wrote a whole table in its thoughts, and the turn ended there."""
    client = _NoRoomAtFirst(1)

    answer, memory = _ask(client)

    assert answer == "Done."
    first, second = client.prompts
    assert "left no room" in second
    assert "left no room" not in first
    # The model never said that, and neither did the user.
    assert [message.role for message in memory.history] == ["user", "assistant"]


def test_there_is_only_one_more_try() -> None:
    client = _NoRoomAtFirst(9)

    answer, _memory = _ask(client)

    assert "agent.max_tokens" in answer
    assert len(client.prompts) == 2


def test_the_last_step_names_the_output_limit() -> None:
    answer, _memory = _ask(_NoRoomAtFirst(9), steps=1)

    assert "agent.max_tokens" in answer
