"""A turn that is over does nothing more."""

from __future__ import annotations

import json
import threading
import time
from collections.abc import Callable, Iterator

import pytest

from hachi.core.agent import ExecutionLoop, SubAgentMemory, ToolRegistry
from hachi.core.llm import CostTracker, LLMResponse, OpenAICompatibleClient, TokenUsage, ToolCall
from hachi.gateway.orchestrator import AgentSession
from tests.integration.model_server import ModelServer, configure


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


@pytest.mark.parametrize("ended_by", ["time limit", "Stop"])
def test_a_call_that_is_cut_off_is_counted(chosen: ModelServer, ended_by: str) -> None:
    """BB-552: the provider bills it, and neither `/spend` nor a cap knew about it."""
    asked = threading.Event()

    def _stay_silent() -> None:
        asked.set()
        time.sleep(5)

    chosen.during_answer = _stay_silent
    tracker = CostTracker()
    loop = ExecutionLoop(
        OpenAICompatibleClient(base_url=f"{chosen.url}/v1", model="m"),
        ToolRegistry(),
        SubAgentMemory(),
        cost_tracker=tracker,
        max_wall_seconds=1 if ended_by == "time limit" else 60,
    )
    loop.add_user_message("One token has about two or three bytes. " * 100)
    if ended_by == "Stop":
        threading.Thread(target=lambda: asked.wait(10) and loop.cancel()).start()

    loop.run()
    loop.shutdown()

    spent = tracker.snapshot()
    assert spent.input_tokens == 1_600  # 4,000 bytes, counted once
    assert spent.output_tokens == 3  # "Noted."


@pytest.mark.parametrize("ended_by", ["time limit", "Stop"])
def test_the_model_knows_the_text_that_was_cut_off(
    chosen: ModelServer, boot: Callable[[], AgentSession], ended_by: str
) -> None:
    """BB-553: after a Stop, "continue" reached a model that knew nothing of its own text."""
    configure(chosen, "openai-compatible", "own-model")
    session = boot()
    has_written = threading.Event()

    def _fall_silent() -> None:
        has_written.set()
        time.sleep(5)

    chosen.during_answer = _fall_silent
    if ended_by == "Stop":
        threading.Thread(target=lambda: has_written.wait(10) and session.loop.cancel()).start()
    else:
        session.loop.max_wall_seconds = 1
    assert "Noted." in session.chat("Tell me a story")

    chosen.during_answer = lambda: None
    session.loop.max_wall_seconds = 60
    session.chat("continue")

    [*_, last] = [json.loads(r["body"]) for r in chosen.requests if r["stream"]]
    said = [m for m in last["messages"] if m["role"] != "system"]
    assert [message["role"] for message in said] == ["user", "assistant", "user"]
    assert str(said[1]["content"]).count("Noted.") == 1
