"""BB-1352: text with a lone surrogate is repaired, and all other text is left alone."""

from __future__ import annotations

from collections.abc import Generator
from typing import Any

import pytest

from hachi.core.llm import (
    BaseLLMClient,
    LLMResponse,
    Message,
    ToolCall,
    repair_json,
    repair_text,
    stream_well_formed,
)


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("\ud800", "\ufffd"),
        ("a\udc00b", "a\ufffdb"),
        ("\ud83d\ude00", "\U0001f600"),
        ("\ud800\ud83d\ude00", "\ufffd\U0001f600"),
        ("\U0001f600\ud83d", "\U0001f600\ufffd"),
        ("\ufeffbyte order mark \udfff", "\ufeffbyte order mark \ufffd"),
    ],
)
def test_a_lone_surrogate_becomes_the_replacement_character(text: str, expected: str) -> None:
    assert repair_text(text) == expected


def test_valid_text_comes_back_as_the_same_object() -> None:
    text = "नमस्ते \U0001f600 e\u0301 \ufffd \x00"
    value = {"text": text, "items": [text, 1, None, {"deep": text}]}
    assert repair_text(text) is text
    assert repair_json(value) is value


def test_every_string_and_key_of_a_json_value_is_repaired() -> None:
    value = {"k\ud800": ["\udfff", {"n": 1.5, "t": True, "s": "fine"}], "none": None}
    assert repair_json(value) == {
        "k\ufffd": ["\ufffd", {"n": 1.5, "t": True, "s": "fine"}],
        "none": None,
    }


class _Client(BaseLLMClient):
    """Records the request and streams a scripted reply."""

    def __init__(self, deltas: list[str], tool_calls: list[ToolCall] | None = None) -> None:
        self.deltas = deltas
        self.tool_calls = tool_calls or []
        self.request: dict[str, Any] = {}

    def generate(self, messages: list[Message], *_args: Any, **_kwargs: Any) -> LLMResponse:
        raise NotImplementedError

    def generate_stream(self, **request: Any) -> Generator[str, None, LLMResponse]:  # type: ignore[override]
        self.request = request
        yield from self.deltas
        return LLMResponse(content="".join(self.deltas), tool_calls=self.tool_calls)


def _drain(stream: Generator[str, None, LLMResponse | None]) -> tuple[list[str], LLMResponse]:
    deltas: list[str] = []
    while True:
        try:
            deltas.append(next(stream))
        except StopIteration as end:
            return deltas, end.value


def test_no_part_of_the_request_keeps_a_lone_surrogate() -> None:
    client = _Client(["ok"])
    history = [Message(role="user", content="hi \ud800")]
    _drain(
        stream_well_formed(
            client,
            messages=history,
            system_prompt="cwd is /tmp/\udce9",
            dynamic_system="recalled \ud800",
            tools=[{"name": "mcp_tool", "description": "from a server \ud800"}],
        )
    )
    assert client.request["messages"][0].content == "hi \ufffd"
    assert client.request["system_prompt"] == "cwd is /tmp/\ufffd"
    assert client.request["dynamic_system"] == "recalled \ufffd"
    assert client.request["tools"][0]["description"] == "from a server \ufffd"
    assert history[0].content == "hi \ufffd"


def test_a_pair_split_over_two_deltas_is_joined() -> None:
    deltas, response = _drain(stream_well_formed(_Client(["a\ud83d", "\ude00b"]), messages=[]))
    assert deltas == ["a", "\U0001f600b"]
    assert response.content == "a\U0001f600b"


def test_the_arguments_of_a_tool_call_are_repaired() -> None:
    call = ToolCall(id="1", name="write_file", input={"content": "x\ud800", "lines": ["\udfff"]})
    _deltas, response = _drain(stream_well_formed(_Client([], [call]), messages=[]))
    assert response.tool_calls[0].input == {"content": "x\ufffd", "lines": ["\ufffd"]}
