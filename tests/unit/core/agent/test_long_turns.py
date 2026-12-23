"""A turn with many steps keeps the request and what the steps found (BB-466)."""

from __future__ import annotations

import json
import re
from collections.abc import Generator
from typing import Any

from hachi.core.agent import ExecutionLoop, ToolRegistry
from hachi.core.llm import BaseLLMClient, LLMResponse, Message, TokenUsage, ToolCall
from hachi.core.memory import MemoryManager

REQUEST = "Follow the chain of files to its end and answer with MARZIPAN and the sum."
_SCHEMA = {
    "name": "read_part",
    "description": "Read a part.",
    "input_schema": {"type": "object", "properties": {"part": {"type": "integer"}}},
}


class _Reader(BaseLLMClient):
    """A model that reads one part per step, and keeps what it was sent each time."""

    model = "fake-model"

    def __init__(self, parts: int) -> None:
        self._parts = parts
        self.requests: list[str] = []

    def generate(self, messages: list[Message], **_kwargs: Any) -> LLMResponse:
        self.requests.append(json.dumps([m.content for m in messages]))
        part = len(self.requests)
        calls = [ToolCall(id=f"call-{part}", name="read_part", input={"part": part})]
        done = part > self._parts
        return LLMResponse(
            content="MARZIPAN" if done else "",
            tool_calls=[] if done else calls,
            usage=TokenUsage(),
        )

    def generate_stream(self, **kwargs: Any) -> Generator[str, None, LLMResponse]:
        yield from ()
        return self.generate(**kwargs)


def _run(
    model: _Reader, memory: MemoryManager, *, result: str = "The number is {}.", steps: int = 40
) -> str:
    registry = ToolRegistry()
    registry.register(_SCHEMA, lambda part: result.format(1000 + part))
    loop = ExecutionLoop(model, registry, memory, base_system_prompt="Be brief.")
    loop.add_user_message(REQUEST)
    return loop.run(max_iterations=steps)


def _after_a_first_turn(**limits: int) -> MemoryManager:
    memory = MemoryManager(**limits)
    memory.add_message(Message(role="user", content="Please answer with just: ready"))
    memory.add_message(Message(role="assistant", content="ready"))
    return memory


def test_each_step_of_a_long_turn_sees_the_request() -> None:
    model = _Reader(parts=30)

    answer = _run(model, _after_a_first_turn(max_active_messages=30))

    assert answer == "MARZIPAN"
    assert [step for step, sent in enumerate(model.requests, 1) if REQUEST not in sent] == []


def test_the_last_step_of_a_long_turn_sees_what_each_step_found() -> None:
    model = _Reader(parts=30)

    _run(model, _after_a_first_turn(max_active_messages=30))

    last = model.requests[-1]
    assert [part for part in range(1, 31) if str(1000 + part) not in last] == []


def test_the_first_turn_of_a_conversation_keeps_its_first_result() -> None:
    model = _Reader(parts=30)

    _run(model, MemoryManager(max_active_messages=30))

    assert "1001" in model.requests[-1]
    assert "unavailable" not in model.requests[-1]


def test_a_long_turn_with_large_results_keeps_the_request_and_the_calls() -> None:
    model = _Reader(parts=30)

    _run(model, _after_a_first_turn(), result="{} " + "word " * 1_500)

    last = model.requests[-1]
    assert REQUEST in last
    # A call is a block of its own, or a line in the list of dropped steps.
    assert {int(part) for part in re.findall(r'part\\*": (\d+)', last)} == set(range(1, 31))


class _NoteTaker(_Reader):
    """A model that writes down what it has read when it is asked to."""

    def generate(self, messages: list[Message], **kwargs: Any) -> LLMResponse:
        response = super().generate(messages, **kwargs)
        newest = messages[-1].content
        asked = isinstance(newest, list) and "Write down now" in str(newest[-1])
        seen = re.findall(r"\b10\d\d\b", json.dumps([m.content for m in messages]))
        notes = f"Notes: {' '.join(dict.fromkeys(seen))}" if asked else response.content
        return response.model_copy(update={"content": notes})


def test_the_model_can_take_notes_before_old_results_are_shortened() -> None:
    """The number is in the middle of each result, which isn't what stays of it."""
    model = _NoteTaker(parts=30)

    _run(model, _after_a_first_turn(), result="word " * 700 + "{} " + "word " * 100)

    last = model.requests[-1]
    assert max(map(len, model.requests)) < 4 * 24_000
    assert [part for part in range(1, 31) if str(1000 + part) not in last] == []
