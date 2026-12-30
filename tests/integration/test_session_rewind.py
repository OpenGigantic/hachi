"""A send can rewind the conversation to just before an earlier turn.

These tests drive a real AgentSession, MemoryManager, SessionStore, and ToolRegistry
with the real workflow tools. The model is faked: it answers "reply to <the latest
user message>", and it suspends the workflow the way the real model does, by calling
the suspend tool. The collaborators these turns don't use (skills, MCP, integrations,
and permissions) are mocks.
"""

from __future__ import annotations

import contextlib
import logging
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock

import pytest

from hachi.core.agent import ExecutionLoop, ToolRegistry
from hachi.core.errors import RewindError
from hachi.core.events import SESSION_REWOUND
from hachi.core.llm import LLMResponse, Message, ToolCall, today_utc_str
from hachi.core.memory import InMemoryProvider, MemoryManager
from hachi.core.runtime.state import RunStatus
from hachi.core.runtime.store import RunStateStore
from hachi.core.runtime.waits import get_wait_registry
from hachi.core.sessions import SessionStore
from hachi.gateway._running_turns import RunningTurns
from hachi.gateway.orchestrator import AgentSession
from hachi.gateway.turns import TurnRequest
from hachi.tools.workflow_tools import register_workflow_tools


def _latest_user_text(messages: list[Message]) -> str:
    for message in reversed(messages):
        if message.role == "user" and isinstance(message.content, str):
            return message.content
    return ""


class _FakeModel:
    """Answers the latest user message; asks to suspend when told to wait."""

    def __init__(self) -> None:
        self.calls: list[dict[str, Any]] = []
        self.fail_on: set[str] = set()

    def generate_stream(self, **kwargs: Any) -> Any:
        self.calls.append(kwargs)
        text = _latest_user_text(kwargs["messages"])
        if text in self.fail_on:
            self.fail_on.discard(text)
            raise RuntimeError("the model is unavailable")
        if text.startswith("wait") and kwargs["messages"][-1].role == "user":
            response = LLMResponse(
                content="",
                tool_calls=[
                    ToolCall(
                        id="call-1",
                        name="core_suspend_workflow",
                        input={"reason": "waiting for approval", "wait_key": "approve-1"},
                    )
                ],
                stop_reason="tool_use",
            )
        else:
            response = LLMResponse(content=f"reply to {text}", stop_reason="end_turn")
        if False:
            yield ""
        return response

    def generate(self, **_kwargs: Any) -> LLMResponse:
        # Title generation; failing makes the titler use the first line of the message.
        raise RuntimeError("no titles from the fake model")


def _session(
    tmp_path: Path, events: list[tuple[str, dict[str, Any]]] | None = None
) -> tuple[AgentSession, SessionStore, _FakeModel]:
    model = _FakeModel()
    memory = MemoryManager(max_active_messages=100)
    registry = ToolRegistry()
    register_workflow_tools(registry)
    llm_client = MagicMock()
    llm_client.generate_stream.side_effect = model.generate_stream
    llm_client.generate.side_effect = model.generate
    loop = ExecutionLoop(
        llm_client=llm_client, registry=registry, memory=memory, base_system_prompt="system"
    )
    skill_engine = MagicMock()
    skill_engine.search.return_value = []
    mcp_manager = MagicMock()
    mcp_manager.get_tools.return_value = []
    sink = events if events is not None else []
    session = AgentSession(
        loop=loop,
        skill_engine=skill_engine,
        memory=memory,
        integrations=MagicMock(),
        mcp_manager=mcp_manager,
        permission_gate=MagicMock(),
        model_name="test-model",
        event_emitter=lambda name, payload: sink.append((name, payload)),
    )
    store = SessionStore(db_path=str(tmp_path / "sessions.db"))
    session.set_session_store(store, model="test-model")
    return session, store, model


def _send(session: AgentSession, text: str, turn_id: str, rewind_to: str | None = None) -> str:
    return session.chat(text, turn=TurnRequest(turn_id=turn_id, rewind_to=rewind_to))


def _send_with_key(session: AgentSession, text: str, turn_id: str, request_id: str) -> str:
    """Send *text* as the gateway does, with the client's idempotency key *request_id*."""
    with RunningTurns().answer(set(), request_id):
        return _send(session, text, turn_id)


def _user_texts(session: AgentSession) -> list[str]:
    return [
        m.content for m in session.memory.history if m.role == "user" and isinstance(m.content, str)
    ]


def _store_id(session: AgentSession) -> str:
    """Return the SessionStore id the session logs its turns under."""
    return session.snapshot_session_state().session_id


def _transcript(store: SessionStore, session: AgentSession) -> list[str]:
    return [row["content"] for row in store.get_session_messages(_store_id(session))]


def _title(store: SessionStore, session: AgentSession) -> str | None:
    row = store.get_session(_store_id(session))
    return None if row is None else row.get("title")


def test_an_edit_replaces_the_turn_and_everything_after_it(tmp_path: Path) -> None:
    session, store, model = _session(tmp_path)
    _send(session, "q1", "aaaa0001")
    _send(session, "q2", "aaaa0002")
    _send(session, "q3", "aaaa0003")

    reply = _send(session, "q2 edited", "aaaa0004", rewind_to="aaaa0002")

    assert reply == "reply to q2 edited"
    assert _user_texts(session) == ["q1", "q2 edited"]
    assert _transcript(store, session) == ["q1", "reply to q1", "q2 edited", "reply to q2 edited"]
    seen = [m.content for m in model.calls[-1]["messages"] if isinstance(m.content, str)]
    assert "q2" not in seen
    assert "q3" not in seen


def test_an_edit_finds_the_exact_turn_among_repeated_prompts(tmp_path: Path) -> None:
    session, store, _model = _session(tmp_path)
    _send(session, "yes", "aaaa0001")
    _send(session, "no", "aaaa0002")
    _send(session, "yes", "aaaa0003")

    _send(session, "maybe", "aaaa0004", rewind_to="aaaa0003")

    assert _user_texts(session) == ["yes", "no", "maybe"]
    assert _transcript(store, session)[:4] == ["yes", "reply to yes", "no", "reply to no"]


def test_an_unknown_turn_is_refused_and_nothing_changes(tmp_path: Path) -> None:
    session, store, model = _session(tmp_path)
    _send(session, "q1", "aaaa0001")
    calls_before = len(model.calls)

    with pytest.raises(RewindError) as raised:
        _send(session, "edited", "aaaa0002", rewind_to="ffff0000")

    assert raised.value.code == "turn_not_found"
    assert len(model.calls) == calls_before
    assert _user_texts(session) == ["q1"]
    assert _transcript(store, session) == ["q1", "reply to q1"]


def test_an_edit_is_refused_when_the_daily_spending_cap_would_block_it(tmp_path: Path) -> None:
    session, store, _model = _session(tmp_path)
    _send(session, "q1", "aaaa0001")
    _send(session, "q2", "aaaa0002")
    store.record_daily_cost(today_utc_str(), 5.0)
    session._max_daily_cost_usd = 1.0

    with pytest.raises(RewindError) as raised:
        _send(session, "q2 edited", "aaaa0003", rewind_to="aaaa0002")

    assert raised.value.code == "daily_cap_reached"
    assert _transcript(store, session) == ["q1", "reply to q1", "q2", "reply to q2"]


def test_retrying_an_edit_whose_rewind_already_happened_runs_it(tmp_path: Path) -> None:
    session, store, model = _session(tmp_path)
    _send(session, "q1", "aaaa0001")
    _send(session, "q2", "aaaa0002")
    model.fail_on.add("q2 edited")
    with pytest.raises(RuntimeError):
        _send(session, "q2 edited", "aaaa0003", rewind_to="aaaa0002")

    reply = _send(session, "q2 edited", "aaaa0004", rewind_to="aaaa0002")

    assert reply == "reply to q2 edited"
    assert _user_texts(session) == ["q1", "q2 edited"]
    assert _transcript(store, session) == ["q1", "reply to q1", "q2 edited", "reply to q2 edited"]
    seen_users = [
        m.content
        for m in model.calls[-1]["messages"]
        if m.role == "user" and isinstance(m.content, str)
    ]
    assert seen_users == ["q1", "q2 edited"]


def test_an_edit_cancels_a_run_waiting_on_a_removed_turn(tmp_path: Path) -> None:
    session, _store, _model = _session(tmp_path)
    _send(session, "q1", "aaaa0001")
    _send(session, "wait for my approval", "aaaa0002")
    with contextlib.closing(RunStateStore()) as runs:
        (waiting,) = runs.by_session(_store_id(session))
    assert waiting.status is RunStatus.WAITING
    assert waiting.payload["turn_id"] == "aaaa0002"

    _send(session, "never mind", "aaaa0003", rewind_to="aaaa0002")

    with contextlib.closing(RunStateStore()) as runs:
        run = runs.get(waiting.run_id)
    assert run is not None
    assert run.status is RunStatus.CANCELLED
    assert get_wait_registry().get_condition(waiting.run_id) is None


def test_editing_the_first_message_titles_the_conversation_again(tmp_path: Path) -> None:
    session, store, _model = _session(tmp_path)
    _send(session, "Book a hotel in Porto", "aaaa0001")
    assert _title(store, session) == "Book a hotel in Porto"

    _send(session, "Plan a trip to Lisbon", "aaaa0002", rewind_to="aaaa0001")

    assert _title(store, session) == "Plan a trip to Lisbon"


def test_an_edit_recalls_memory_for_its_own_text_not_a_removed_turn(tmp_path: Path) -> None:
    session, _store, model = _session(tmp_path)
    provider = InMemoryProvider()
    provider.upsert("Porto hotel booked for March")
    provider.upsert("Lisbon flight leaves Friday")
    session.set_memory_provider(provider)
    _send(session, "hi", "aaaa0001")
    _send(session, "tell me about Porto", "aaaa0002")
    _send(session, "and the Porto hotel?", "aaaa0003")  # prefetches Porto recall

    _send(session, "tell me about Lisbon", "aaaa0004", rewind_to="aaaa0002")

    recall = str(model.calls[-1].get("dynamic_system", ""))
    assert "Lisbon flight leaves Friday" in recall
    assert "Porto hotel" not in recall


def test_an_edit_records_a_rewound_event(tmp_path: Path) -> None:
    events: list[tuple[str, dict[str, Any]]] = []
    session, _store, _model = _session(tmp_path, events)
    _send(session, "q1", "aaaa0001")
    _send(session, "q2", "aaaa0002")
    _send(session, "q3", "aaaa0003")

    _send(session, "q2 edited", "aaaa0004", rewind_to="aaaa0002")

    rewound = [payload for name, payload in events if name == SESSION_REWOUND]
    assert rewound == [
        {"turn_id": "aaaa0002", "session_id": _store_id(session), "removed_turns": 2}
    ]


def test_a_failed_turn_is_replaced_when_a_retry_sends_it_again(tmp_path: Path) -> None:
    session, store, model = _session(tmp_path)
    _send(session, "q1", "aaaa0001")
    model.fail_on.add("hello")

    with pytest.raises(RuntimeError, match="the model is unavailable"):
        _send(session, "hello", "aaaa0002")

    # The failed question stays until the next send shows whether it is a retry.
    assert _user_texts(session) == ["q1", "hello"]
    assert _transcript(store, session) == ["q1", "reply to q1"]

    reply = _send(session, "hello", "aaaa0003")

    assert reply == "reply to hello"
    assert _user_texts(session) == ["q1", "hello"]
    seen_users = [
        m.content
        for m in model.calls[-1]["messages"]
        if m.role == "user" and isinstance(m.content, str)
    ]
    assert seen_users == ["q1", "hello"]


def test_a_new_message_after_a_failed_turn_keeps_the_question_and_note(tmp_path: Path) -> None:
    session, _store, model = _session(tmp_path)
    _send(session, "q1", "aaaa0001")
    model.fail_on.add("q2")

    with pytest.raises(RuntimeError, match="the model is unavailable"):
        _send(session, "q2", "aaaa0002")

    assert _send(session, "q3", "aaaa0003") == "reply to q3"
    assert _user_texts(session) == ["q1", "q2", "q3"]
    messages = model.calls[-1]["messages"]
    assert [m.role for m in messages] == ["user", "assistant", "user", "assistant", "user"]
    assert messages[3].content == "[This message got no answer.]"


def test_a_new_message_with_a_new_key_is_not_a_retry(tmp_path: Path) -> None:
    session, _store, model = _session(tmp_path)
    _send_with_key(session, "q1", "aaaa0001", "key-0")
    model.fail_on.add("hello")

    with pytest.raises(RuntimeError, match="the model is unavailable"):
        _send_with_key(session, "hello", "aaaa0002", "key-1")

    assert _send_with_key(session, "hello", "aaaa0003", "key-2") == "reply to hello"
    assert _user_texts(session) == ["q1", "hello", "hello"]
    messages = model.calls[-1]["messages"]
    assert [m.role for m in messages] == ["user", "assistant", "user", "assistant", "user"]


def test_a_retry_with_the_same_key_replaces_the_failed_turn(tmp_path: Path) -> None:
    session, _store, model = _session(tmp_path)
    _send_with_key(session, "q1", "aaaa0001", "key-0")
    model.fail_on.add("hello")

    with pytest.raises(RuntimeError, match="the model is unavailable"):
        _send_with_key(session, "hello", "aaaa0002", "key-1")

    assert _send_with_key(session, "hello", "aaaa0003", "key-1") == "reply to hello"
    assert _user_texts(session) == ["q1", "hello"]
    seen_users = [
        m.content
        for m in model.calls[-1]["messages"]
        if m.role == "user" and isinstance(m.content, str)
    ]
    assert seen_users == ["q1", "hello"]


def test_a_failed_turn_that_used_a_tool_keeps_its_history_on_retry(tmp_path: Path) -> None:
    session, _store, model = _session(tmp_path)
    session.loop.registry.register(
        {
            "name": "ping_tool",
            "description": "Return pong.",
            "input_schema": {"type": "object", "properties": {}, "required": []},
        },
        lambda: "pong",
    )
    session.memory.signal_skill_switch("research")
    _send(session, "q1", "aaaa0001")

    step = {"count": 0}

    def _tool_then_fail(**_kwargs: Any) -> Any:
        step["count"] += 1
        if step["count"] == 1:
            if False:
                yield ""
            return LLMResponse(
                content="",
                tool_calls=[ToolCall(id="call-ping", name="ping_tool", input={})],
                stop_reason="tool_use",
            )
        session.memory.signal_skill_switch("broken_skill")
        raise RuntimeError("provider failed after tool call")
        if False:
            yield ""

    session.loop.llm_client.generate_stream.side_effect = _tool_then_fail

    with pytest.raises(RuntimeError, match="provider failed after tool call"):
        _send(session, "run tool", "aaaa0002")

    # A tool ran, so the failed turn and the skill it chose stay in memory.
    assert _user_texts(session) == ["q1", "run tool"]
    assert any(
        m.role == "assistant" and isinstance(m.content, list) for m in session.memory.history
    )
    assert any(m.role == "user" and isinstance(m.content, list) for m in session.memory.history)
    assert session.memory.active_skill == "broken_skill"

    session.loop.llm_client.generate_stream.side_effect = model.generate_stream
    assert _send(session, "run tool", "aaaa0003") == "reply to run tool"
    assert session.memory.active_skill == "broken_skill"
    assert _user_texts(session)[-1] == "run tool"
    assert any("ping_tool" in str(m.content) for m in model.calls[-1]["messages"])


def test_a_failed_turn_rebuilds_memory_from_transcript_if_compacted_mid_turn(
    tmp_path: Path,
) -> None:
    session, store, model = _session(tmp_path)
    _send(session, "q1", "aaaa0001")
    _send(session, "q2", "aaaa0002")

    def _compact_then_fail(**_kwargs: Any) -> Any:
        # Mid-turn compaction evicts the pending user message.
        session.memory._history = [Message(role="assistant", content="summary")]
        raise RuntimeError("mid-turn failure after compaction")
        if False:
            yield ""

    session.loop.llm_client.generate_stream.side_effect = _compact_then_fail

    with pytest.raises(RuntimeError, match="mid-turn failure after compaction"):
        _send(session, "q3", "aaaa0003")

    session.loop.llm_client.generate_stream.side_effect = model.generate_stream
    assert _send(session, "q3", "aaaa0004") == "reply to q3"
    assert _user_texts(session) == ["q1", "q2", "q3"]
    assert _transcript(store, session) == [
        "q1",
        "reply to q1",
        "q2",
        "reply to q2",
        "q3",
        "reply to q3",
    ]


def test_a_failed_rollback_does_not_stop_the_retry(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    session, _store, model = _session(tmp_path)
    _send(session, "q1", "aaaa0001")

    def _busy_then_fail(**_kwargs: Any) -> Any:
        session.memory._compaction_in_flight = True
        session.memory._history.append(
            Message(role="assistant", content=session.memory._COMPACTION_PLACEHOLDER_SENTINEL)
        )
        raise RuntimeError("original provider error")
        if False:
            yield ""

    session.loop.llm_client.generate_stream.side_effect = _busy_then_fail

    with pytest.raises(RuntimeError, match="original provider error"):
        _send(session, "q2", "aaaa0002")

    session.loop.llm_client.generate_stream.side_effect = model.generate_stream
    with caplog.at_level(logging.WARNING, logger="hachi.gateway.turn_rewind"):
        assert _send(session, "q2", "aaaa0003") == "reply to q2"
    assert "Couldn't replace the failed turn in memory" in caplog.text
