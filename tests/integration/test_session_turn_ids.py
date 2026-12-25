"""Every chat send names its turn, so a later send can refer back to it."""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock, patch

from fastapi.testclient import TestClient

from hachi.core.agent import ExecutionLoop, ToolRegistry
from hachi.core.errors import RewindError
from hachi.core.events import SESSION_CHAT_STARTED
from hachi.core.llm import LLMResponse
from hachi.core.memory import MemoryManager
from hachi.core.sessions import SessionStore
from hachi.gateway.control_plane import GatewayControlPlane
from hachi.gateway.fastapi_app import create_gateway_app
from hachi.gateway.orchestrator import AgentSession
from hachi.gateway.turns import TurnRequest

_CONNECT = {
    "client_id": "turn-client",
    "surface": "web",
    "protocol_version": "1.0",
    "capabilities": ["events"],
}
_TURN_ID = re.compile(r"^[0-9a-f]{8}$")


class _RecordingChat:
    """on_chat double that records the turn each send carried."""

    def __init__(self) -> None:
        self.turns: list[TurnRequest | None] = []

    def __call__(self, _session_id: str, prompt: str, *, turn: TurnRequest | None = None) -> str:
        self.turns.append(turn)
        return f"reply to {prompt}"


def _client(chat: _RecordingChat) -> tuple[TestClient, str]:
    client = TestClient(create_gateway_app(GatewayControlPlane(on_chat=chat)))
    session_id = client.post("/sessions", json=_CONNECT).json()["session_id"]
    return client, session_id


def test_send_returns_the_turn_id_it_ran_under() -> None:
    chat = _RecordingChat()
    client, session_id = _client(chat)

    body = client.post(f"/sessions/{session_id}/messages", json={"prompt": "hi"}).json()

    assert _TURN_ID.match(body["turn_id"])
    assert chat.turns == [TurnRequest(turn_id=body["turn_id"])]


def test_each_send_gets_its_own_turn_id() -> None:
    client, session_id = _client(_RecordingChat())

    first = client.post(f"/sessions/{session_id}/messages", json={"prompt": "one"}).json()
    second = client.post(f"/sessions/{session_id}/messages", json={"prompt": "two"}).json()

    assert first["turn_id"] != second["turn_id"]


def test_a_slash_command_reply_has_no_turn_id() -> None:
    chat = _RecordingChat()
    client, session_id = _client(chat)

    body = client.post(f"/sessions/{session_id}/messages", json={"prompt": "/help"}).json()

    assert "turn_id" not in body
    assert chat.turns == []


def test_a_replayed_send_returns_the_original_turn_id(tmp_path: Path) -> None:
    store = SessionStore(db_path=str(tmp_path / "s.db"))
    chat = _RecordingChat()
    with patch("hachi.gateway.routes.sessions.resolve_session_store", return_value=store):
        client, session_id = _client(chat)
        headers = {"Idempotency-Key": "edit-1"}
        url = f"/sessions/{session_id}/messages"
        first = client.post(url, json={"prompt": "hi"}, headers=headers).json()
        second = client.post(url, json={"prompt": "hi"}, headers=headers).json()

    assert second["turn_id"] == first["turn_id"]
    assert len(chat.turns) == 1


def _agent_session(events: list[tuple[str, dict[str, Any]]]) -> AgentSession:
    """Return an AgentSession whose model always answers "reply"."""

    def _stream_once(**_kwargs: Any) -> Any:
        if False:
            yield ""
        return LLMResponse(content="reply", tool_calls=[], stop_reason="end_turn", usage={})

    memory = MemoryManager(max_active_messages=100)
    registry = ToolRegistry()
    llm_client = MagicMock()
    llm_client.generate_stream.side_effect = _stream_once
    loop = ExecutionLoop(
        llm_client=llm_client, registry=registry, memory=memory, base_system_prompt="system"
    )
    skill_engine = MagicMock()
    skill_engine.search.return_value = []
    mcp_manager = MagicMock()
    mcp_manager.get_tools.return_value = []
    return AgentSession(
        loop=loop,
        skill_engine=skill_engine,
        memory=memory,
        integrations=MagicMock(),
        mcp_manager=mcp_manager,
        permission_gate=MagicMock(),
        model_name="test-model",
        event_emitter=lambda name, payload: events.append((name, payload)),
    )


def test_the_agent_runs_the_turn_under_the_id_it_was_given() -> None:
    events: list[tuple[str, dict[str, Any]]] = []
    session = _agent_session(events)

    session.chat("hi", turn=TurnRequest(turn_id="0123abcd"))

    started = [payload for name, payload in events if name == SESSION_CHAT_STARTED]
    assert [payload["turn_id"] for payload in started] == ["0123abcd"]


def test_the_agent_names_a_turn_itself_when_the_caller_does_not() -> None:
    events: list[tuple[str, dict[str, Any]]] = []
    session = _agent_session(events)

    session.chat("hi")

    started = [payload for name, payload in events if name == SESSION_CHAT_STARTED]
    assert len(started) == 1
    assert _TURN_ID.match(started[0]["turn_id"])


def test_a_send_passes_the_turn_to_rewind_to_through_to_the_runtime() -> None:
    chat = _RecordingChat()
    client, session_id = _client(chat)

    body = client.post(
        f"/sessions/{session_id}/messages",
        json={"prompt": "edited question", "rewind_to_turn_id": "0123abcd"},
    ).json()

    assert chat.turns == [TurnRequest(turn_id=body["turn_id"], rewind_to="0123abcd")]


def test_a_malformed_turn_to_rewind_to_fails_validation() -> None:
    chat = _RecordingChat()
    client, session_id = _client(chat)

    response = client.post(
        f"/sessions/{session_id}/messages",
        json={"prompt": "edited question", "rewind_to_turn_id": "not-a-turn"},
    )

    assert response.status_code == 422
    assert chat.turns == []


def test_a_slash_command_cannot_rewind() -> None:
    """A slash command with a rewind is a 422, not a 500 (BB-353)."""
    chat = _RecordingChat()
    client, session_id = _client(chat)

    response = client.post(
        f"/sessions/{session_id}/messages",
        json={"prompt": "/model", "rewind_to_turn_id": "0123abcd"},
    )

    assert response.status_code == 422
    assert chat.turns == []


def test_a_refused_rewind_returns_409_in_the_shared_error_shape() -> None:
    def _refuse(_session_id: str, _prompt: str, *, turn: TurnRequest | None = None) -> str:
        raise RewindError("Hachi can't go back to that message anymore.", code="turn_not_found")

    client = TestClient(create_gateway_app(GatewayControlPlane(on_chat=_refuse)))
    session_id = client.post("/sessions", json=_CONNECT).json()["session_id"]

    response = client.post(
        f"/sessions/{session_id}/messages",
        json={"prompt": "edited question", "rewind_to_turn_id": "0123abcd"},
    )

    assert response.status_code == 409
    assert response.json() == {
        "code": "turn_not_found",
        "message": "Hachi can't go back to that message anymore.",
        "details": None,
    }
