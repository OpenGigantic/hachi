"""What Claude's prompt cache holds from one request to the next.

``_PromptCache`` follows the documented rules: a request writes what stands before each of
its breakpoints, and it reads the longest such part that is at most 20 positions before one
of its own. A run of tool calls or of tool results is one position.
"""

from __future__ import annotations

import json
from typing import Any

import pytest

from hachi.core.llm import AnthropicClient, Message, ToolCall
from hachi.core.llm._tool_call_metadata import tool_use_history_block

_SYSTEM = "You are Hachi. " * 200
_TOOLS = [{"name": f"tool_{i}", "description": "d" * 200, "input_schema": {}} for i in range(5)]
_RUNS = ("tool_use", "tool_result")


class _PromptCache:
    def __init__(self) -> None:
        self._held: set[str] = set()

    def send(self, request: dict[str, Any]) -> float:
        """Take a request, and return the share of its characters that the cache held."""
        blocks = [("tool", tool) for tool in request["tools"]]
        blocks += [("system", block) for block in request["system"]]
        for message in request["messages"]:
            content = message["content"]
            if isinstance(content, str):
                content = [{"type": "text", "text": content}]
            blocks += [(message["role"], block) for block in content]
        starts: list[str] = []
        position, positions, marked = 0, [], []
        text, kind = "", ""
        for place, block in blocks:
            plain = {key: value for key, value in block.items() if key != "cache_control"}
            text += place + json.dumps(plain)
            is_same_run = place + str(block.get("type")) == kind and block.get("type") in _RUNS
            position += not is_same_run
            kind = place + str(block.get("type"))
            starts.append(text)
            positions.append(position)
            if "cache_control" in block:
                marked.append(len(starts) - 1)
        assert len(marked) <= 4, "Claude refuses a request with more than 4 breakpoints"
        read = [
            len(starts[i])
            for mark in marked
            for i in range(mark + 1)
            if starts[i] in self._held and positions[mark] - positions[i] <= 20
        ]
        self._held.update(starts[mark] for mark in marked)
        return max(read, default=0) / len(text)


def _request(messages: list[Message], turn: int) -> dict[str, Any]:
    client = AnthropicClient(api_key="test-key", model="claude-haiku-5-5")
    dynamic = f"The current local time is: 09:{turn:02}\n--- RECALLED CONTEXT ---\nfact {turn}"
    return client._build_kwargs(messages, _SYSTEM, _TOOLS, dynamic)


def _step(number: int) -> list[Message]:
    """Return a tool call with its result, as the execution loop keeps them."""
    call = tool_use_history_block(ToolCall(id=f"t{number}", name="tool_1", input={"n": number}))
    result = {"type": "tool_result", "tool_use_id": f"t{number}", "content": f"result {number}"}
    text = {"type": "text", "text": f"Step {number}."}
    return [
        Message(role="assistant", content=[text, call]),
        Message(role="user", content=[result]),
    ]


def _history() -> list[Message]:
    return [
        Message(role="user", content="Here is the report. " * 2_000),
        Message(role="assistant", content="I have read it."),
    ]


def test_a_long_first_message_is_paid_for_once() -> None:
    cache = _PromptCache()
    messages = [Message(role="user", content="Here is the report. " * 2_000)]
    cache.send(_request(messages, turn=1))
    messages += [Message(role="assistant", content="Read."), Message(role="user", content="Go on")]

    assert cache.send(_request(messages, turn=2)) > 0.98


@pytest.mark.parametrize("steps", [0, 1, 30])
def test_a_new_turn_finds_the_conversation_in_the_cache(steps: int) -> None:
    """BB-567: the time stood before the messages, so each turn paid for all of them again."""
    cache = _PromptCache()
    messages = [*_history(), Message(role="user", content="What does it say?")]
    cache.send(_request(messages, turn=1))
    for number in range(steps):
        messages += _step(number)
        cache.send(_request(messages, turn=1))
    messages += [
        Message(role="assistant", content="Little."),
        Message(role="user", content="Go on"),
    ]

    assert cache.send(_request(messages, turn=2)) > 0.8


def test_each_step_of_a_turn_finds_the_last_one_in_the_cache() -> None:
    cache = _PromptCache()
    messages = [*_history(), Message(role="user", content="What does it say?")]
    cache.send(_request(messages, turn=1))
    for number in range(5):
        messages += _step(number)
        assert cache.send(_request(messages, turn=1)) > 0.98


def test_what_changes_with_the_turn_follows_the_question() -> None:
    image = {"type": "image", "source": {"type": "url", "url": "https://example.com/a.png"}}
    question = [image, {"type": "text", "text": "What is this?"}]
    messages = [*_history(), Message(role="user", content=question), *_step(0)]

    request = _request(messages, turn=1)

    assert "09:01" not in json.dumps(request["system"])
    *asked, added = request["messages"][2]["content"]
    assert added["type"] == "text" and "09:01" in added["text"] and "fact 1" in added["text"]
    assert asked[0] == image and asked[1]["text"] == "What is this?"
    assert messages[2].content == question
    assert "09:01" not in json.dumps(request["messages"][3:])


def test_without_a_question_the_time_stays_with_the_system_prompt() -> None:
    """Claude takes nothing between a tool call and its result."""
    request = _request(_step(0), turn=1)

    assert "09:01" in request["system"][-1]["text"]
    assert "09:01" not in json.dumps(request["messages"])
