"""What the loop does with a reply that breaks off (BB-376)."""

from __future__ import annotations

from collections.abc import Generator
from typing import Any

import httpx
import pytest

from hachi.core.agent import (
    ExecutionLoop,
    SubAgentMemory,
    ToolRegistry,
    TurnOutcome,
    turn_outcome,
)
from hachi.core.llm import BaseLLMClient, LLMResponse


class _BreakingClient(BaseLLMClient):
    """Streams the given text, and then the connection breaks."""

    model = "gpt-4o"

    def __init__(self, *pieces: str) -> None:
        self.requests = 0
        self._pieces = pieces

    def generate(self, *_args: Any, **_kwargs: Any) -> LLMResponse:
        raise NotImplementedError

    def generate_stream(self, *_args: Any, **_kwargs: Any) -> Generator[str, None, LLMResponse]:
        self.requests += 1
        yield from self._pieces
        raise httpx.ReadError("[Errno 54] refused by a test")

    def list_models(self) -> list[str]:
        return []


def _loop(client: BaseLLMClient) -> ExecutionLoop:
    loop = ExecutionLoop(client, ToolRegistry(), SubAgentMemory())
    loop.add_user_message("do it")
    return loop


def test_text_that_arrived_is_returned_once_and_remembered_as_the_model_wrote_it() -> None:
    client = _BreakingClient("first ", "half")
    loop = _loop(client)

    reply = loop.run()

    assert reply.startswith("first half\n\n[Response incomplete: ")
    assert turn_outcome(reply) is TurnOutcome.BROKEN_OFF
    assert client.requests == 1
    assert loop.memory.history[-1].content == [{"type": "text", "text": "first half"}]


@pytest.mark.parametrize("pieces", [(), (" \n",)], ids=["nothing", "blank"])
def test_break_before_any_text_is_still_an_error(pieces: tuple[str, ...]) -> None:
    with pytest.raises(httpx.ReadError):
        _loop(_BreakingClient(*pieces)).run()
