"""A turn that is over does nothing more."""

from __future__ import annotations

import json
import time
from collections.abc import Callable, Iterator
from typing import Any

import httpx
import pytest

from hachi.core.agent import (
    ExecutionLoop,
    SubAgentMemory,
    ToolRegistry,
    TurnOutcome,
    read_ending,
)
from hachi.core.llm import (
    CostTracker,
    LLMResponse,
    Message,
    OpenAICompatibleClient,
    TokenUsage,
    ToolCall,
)
from hachi.core.memory import MemoryManager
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


def _cut_off(server: ModelServer, loop: ExecutionLoop, ended_by: str) -> None:
    """Let the next answer of *loop* end after its first words."""
    server.during_answer = lambda: time.sleep(10)
    if ended_by == "time limit":
        loop.max_wall_seconds = 3  # A busy computer needs time for the first words.
        return
    tell = loop.on_event

    def _stop_after_the_text(name: str, data: dict[str, Any]) -> None:
        tell(name, data)
        if name == "text_delta":
            loop.cancel()

    loop.on_event = _stop_after_the_text


@pytest.mark.parametrize("ended_by", ["time limit", "Stop"])
def test_a_call_that_is_cut_off_is_counted(chosen: ModelServer, ended_by: str) -> None:
    """BB-552: the provider bills it, and neither `/spend` nor a cap knew about it."""
    tracker = CostTracker()
    model = OpenAICompatibleClient(base_url=f"{chosen.url}/v1", model="m")
    loop = ExecutionLoop(model, ToolRegistry(), SubAgentMemory(), cost_tracker=tracker)
    _cut_off(chosen, loop, ended_by)
    loop.add_user_message("One token has about two or three bytes. " * 100)

    loop.run()
    loop.shutdown()

    spent = tracker.snapshot()
    assert spent.call_count == 1
    assert spent.input_tokens == 1_600  # 4,000 bytes
    assert spent.output_tokens == 3  # "Noted."


class _LosesItsConnection:
    """A model whose connection breaks after the first words."""

    model = "fake"

    def generate_stream(self, **_: object) -> Iterator[str]:
        yield "Noted."
        raise httpx.ReadError("The connection broke.")


def test_a_call_whose_connection_breaks_is_counted() -> None:
    """BB-552: the reply was kept, and its cost was 0."""
    tracker = CostTracker()
    model = _LosesItsConnection()
    loop = ExecutionLoop(model, ToolRegistry(), SubAgentMemory(), cost_tracker=tracker)
    loop.add_user_message("One token has about two or three bytes. " * 100)

    assert loop.run().startswith("Noted.")
    loop.shutdown()

    spent = tracker.snapshot()
    assert (spent.call_count, spent.input_tokens, spent.output_tokens) == (1, 1_600, 3)


def test_the_call_of_a_sub_agent_that_a_stop_ends_is_counted(
    chosen: ModelServer, boot: Callable[[], AgentSession]
) -> None:
    """BB-552: only the calls of the main agent were counted."""
    configure(chosen, "openai-compatible", "own-model")
    chosen.calls = [{"name": "delegate_task", "input": {"role": "researcher", "task": "look"}}]
    session = boot()
    steps = iter([lambda: None, lambda: (session.loop.cancel(), time.sleep(10))])
    chosen.during_answer = lambda: next(steps, lambda: None)() and None

    session.chat("go")

    def _features() -> dict[str, dict[str, float | int]]:
        """What the chat calls used, without the one that writes a title."""
        return session.loop.cost_tracker.per_feature_snapshot()

    ends_at = time.monotonic() + 20
    while (
        sum(int(spent["call_count"]) for spent in _features().values()) < 2
        and time.monotonic() < ends_at
    ):
        time.sleep(0.05)
    features = _features()
    assert len(chosen.chats) == 2
    assert features["chat"]["call_count"] == 1
    assert features["subagent"]["call_count"] == 1
    assert sum(int(spent["input_tokens"]) for spent in features.values()) > 2_000


@pytest.mark.parametrize("ended_by", ["time limit", "Stop"])
def test_the_model_knows_the_text_that_was_cut_off(
    chosen: ModelServer, boot: Callable[[], AgentSession], ended_by: str
) -> None:
    """BB-553: after a Stop, "continue" reached a model that knew nothing of its own text."""
    configure(chosen, "openai-compatible", "own-model")
    session = boot()
    tell = session.loop.on_event
    _cut_off(chosen, session.loop, ended_by)
    assert "Noted." in session.chat("Tell me a story")

    session.loop.on_event, session.loop.max_wall_seconds = tell, 60
    chosen.during_answer = lambda: None
    session.chat("continue")

    [*_, last] = [json.loads(r["body"]) for r in chosen.requests if r["stream"]]
    said = [m for m in last["messages"] if m["role"] != "system"]
    assert [message["role"] for message in said] == ["user", "assistant", "user"]
    assert str(said[1]["content"]).count("Noted.") == 1


class _WritesAndAsksForATool:
    """A model that writes a text and asks for a tool, for 2,000 tokens."""

    model = "gpt-4o"
    max_tokens = 1_000

    def generate_stream(self, **_: object) -> Iterator[str]:
        yield "I look it up."
        calls = [ToolCall(id="a", name="look_up", input={})]
        usage = TokenUsage(input_tokens=1_000, output_tokens=1_000)
        return LLMResponse(content="I look it up.", tool_calls=calls, usage=usage)


@pytest.mark.parametrize(
    ("limit", "lookups"),
    [({"max_tokens_per_turn": 1_900}, 0), ({"max_tokens": 2_500}, 1)],
    ids=["after the reply", "before the next call"],
)
def test_the_text_before_a_spending_limit_is_kept(limit: dict[str, int], lookups: int) -> None:
    """BB-564: the text was on the screen, and then neither in the reply nor in the history."""
    done: list[str] = []
    registry = ToolRegistry()
    schema = {"type": "object", "properties": {}}
    registry.register(
        {"name": "look_up", "description": "", "input_schema": schema}, lambda: done.append("x")
    )
    model = _WritesAndAsksForATool()
    loop = ExecutionLoop(model, registry, SubAgentMemory(), cost_tracker=CostTracker(), **limit)
    loop.add_user_message("go")

    ending = read_ending(loop.run())
    loop.shutdown()

    assert len(done) == lookups
    assert (ending.outcome, ending.text) == (TurnOutcome.SPENDING_LIMIT, "I look it up.")
    assert "I look it up." not in ending.notice
    assert "limits.max_" in ending.notice
    assert str(loop.memory.history).count("I look it up.") == 1
    assert loop.memory.history[-1].role == "assistant"


def test_a_stop_before_any_text_leaves_no_two_questions_in_a_row(
    chosen: ModelServer, boot: Callable[[], AgentSession]
) -> None:
    """BB-565: the chat templates of some local models refuse such a conversation."""
    configure(chosen, "openai-compatible", "own-model")
    session = boot()
    tell = session.loop.on_event
    session.loop.on_event = lambda name, data: (
        tell(name, data),
        session.loop.cancel() if name == "thinking" else None,
    )
    assert session.chat("Tell me a story") == "[CANCELLED]"

    session.loop.on_event = tell
    session.chat("Tell me a joke")

    [*_, last] = [json.loads(r["body"]) for r in chosen.requests if r["stream"]]
    said = [message["role"] for message in last["messages"] if message["role"] != "system"]
    assert said == ["user", "assistant", "user"]


def test_a_stop_does_not_pay_for_a_summary_of_a_long_history(chosen: ModelServer) -> None:
    """BB-565: the note about the Stop made the history too long, so the model was called again."""
    model = OpenAICompatibleClient(base_url=f"{chosen.url}/v1", model="m")
    memory = MemoryManager(llm_client=model, max_active_messages=12)
    roles = ["assistant"] + ["user", "assistant"] * 5
    memory.seed_history([Message(role=role, content="hello") for role in roles])
    loop = ExecutionLoop(model, ToolRegistry(), memory)
    loop.on_event = lambda name, _data: loop.cancel() if name == "text_delta" else None
    chosen.during_answer = lambda: time.sleep(2)
    loop.add_user_message("Tell me a story")
    assert chosen.requests == []

    assert loop.run() == "[CANCELLED] Noted."
    loop.shutdown()

    assert [request["stream"] for request in chosen.requests] == [True]
