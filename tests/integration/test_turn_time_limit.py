"""A turn that is over does nothing more."""

from __future__ import annotations

import time
from collections.abc import Iterator

from hachi.core.agent import ExecutionLoop, SubAgentMemory, ToolRegistry
from hachi.core.llm import LLMResponse, OpenAICompatibleClient, TokenUsage, ToolCall
from tests.integration.model_server import ModelServer


class _AsksForTwoFiles:
    """A model that asks for two files in one step, *after* some seconds."""

    model = "fake"

    def __init__(self, after: float = 0.0) -> None:
        self._after = after

    def generate_stream(self, **_: object) -> Iterator[str]:
        yield "I write two files."
        time.sleep(self._after)
        calls = [ToolCall(id=n, name="write_file", input={"path": n}) for n in ("a", "b")]
        return LLMResponse(content="I write two files.", tool_calls=calls, usage=TokenUsage())


def _run(model: object, *, seconds: float, writing: float = 0.0) -> tuple[str, list[str]]:
    """Run a turn, wait for what it left behind, and return its reply and the files."""
    written: list[str] = []

    def _write(path: str) -> str:
        time.sleep(writing)
        written.append(path)
        return "written"

    registry = ToolRegistry()
    schema = {"type": "object", "properties": {"path": {"type": "string"}}}
    registry.register({"name": "write_file", "description": "", "input_schema": schema}, _write)
    loop = ExecutionLoop(model, registry, SubAgentMemory(), max_wall_seconds=seconds)
    loop.add_user_message("go")
    reply = loop.run(max_iterations=3)
    loop.shutdown(wait=True)
    return reply, written


def test_a_file_that_waited_for_another_is_not_written_any_more() -> None:
    """BB-546: the turn was over, and its second file was written all the same."""
    reply, written = _run(_AsksForTwoFiles(), seconds=0.5, writing=1.0)

    assert reply.startswith("[TIME LIMIT REACHED]")
    assert written == ["a"]


def test_a_tool_that_the_model_asks_for_too_late_does_not_run() -> None:
    """BB-546: the tool ran, although nobody waited for its result."""
    reply, written = _run(_AsksForTwoFiles(after=0.6), seconds=0.5)

    assert reply.startswith("[TIME LIMIT REACHED]")
    assert "I write two files." in reply
    assert written == []


def test_a_silent_model_ends_with_the_turn(chosen: ModelServer) -> None:
    """BB-546: the turn waited for the model's next word, however long that took."""
    chosen.during_answer = lambda: time.sleep(6)
    started = time.monotonic()

    model = OpenAICompatibleClient(base_url=f"{chosen.url}/v1", model="m")
    reply, _ = _run(model, seconds=1)

    assert time.monotonic() - started < 3
    assert reply.startswith("[TIME LIMIT REACHED]")
    assert reply.endswith("Partial: Noted.")
