"""What the gateway says about a turn that ended without an answer (BB-374).

The clients show the ``notice`` and don't read the markers in the reply.
"""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest
from fastapi.testclient import TestClient

from hachi.core.memory import MemoryManager
from hachi.gateway.control_plane import GatewayControlPlane
from hachi.gateway.fastapi_app import create_gateway_app
from hachi.gateway.orchestrator import AgentSession

_CONNECT = {"client_id": "c", "surface": "web", "protocol_version": "1.0", "capabilities": []}

_CAP_REPLY = (
    "[BUDGET LIMIT REACHED] session cost cap reached: $1.00 of $1.00 used. "
    "Raise `limits.max_session_cost_usd`, then start a new session."
)
_CAP_NOTICE = (
    "Hachi stopped before the task was finished, because it reached a spending limit. "
    "Session cost cap reached: $1.00 of $1.00 used. "
    "Raise `limits.max_session_cost_usd`, then start a new session."
)

_UNANSWERED = pytest.mark.parametrize(
    ("reply", "outcome", "notice"),
    [
        ("", "empty", "The model sent an empty reply."),
        (_CAP_REPLY, "spending_limit", _CAP_NOTICE),
        ("[INCOMPLETE] The task reached the 15-iteration limit.", "step_limit", "step limit"),
        ("[CANCELLED] first half", "cancelled", "stopped before it was finished"),
        ("[DECLINED] It could enable harm.", "declined", "It could enable harm. Say it in other"),
    ],
    ids=["empty", "spending-limit", "step-limit", "cancelled", "declined"],
)


def _send(reply: str) -> dict[str, Any]:
    """Send one prompt to a gateway whose agent answers with *reply*."""
    control_plane = GatewayControlPlane(on_chat=lambda _session_id, _prompt, **_turn: reply)
    client = TestClient(create_gateway_app(control_plane))
    session_id = client.post("/sessions", json=_CONNECT).json()["session_id"]
    answer: dict[str, Any] = client.post(
        f"/sessions/{session_id}/messages", json={"prompt": "hi"}
    ).json()
    return answer


@_UNANSWERED
def test_the_answer_says_how_the_turn_ended(reply: str, outcome: str, notice: str) -> None:
    """BB-374: an empty reply was sent as one, with nothing to show in its place."""
    answer = _send(reply)

    assert answer["response"] == reply
    assert answer["outcome"] == outcome
    assert notice in answer["notice"]


@pytest.mark.parametrize(
    ("reply", "outcome"),
    [
        ("All done.", "finished"),
        ("first half\n\n[Response incomplete: The connection broke.]", "broken_off"),
    ],
    ids=["finished", "says-it-itself"],
)
def test_a_reply_with_the_models_answer_needs_no_notice(reply: str, outcome: str) -> None:
    answer = _send(reply)

    assert answer["outcome"] == outcome
    assert "notice" not in answer


@_UNANSWERED
def test_the_completed_event_says_how_the_turn_ended(reply: str, outcome: str, notice: str) -> None:
    """BB-374: a client that follows the stream had only the end of the turn to go by."""
    events: list[tuple[str, dict[str, Any]]] = []
    session = AgentSession(
        loop=SimpleNamespace(
            base_system_prompt="base",
            add_user_message=lambda _text: None,
            run=lambda turn_context: reply,
        ),
        skill_engine=SimpleNamespace(),
        memory=MemoryManager(),
        integrations=SimpleNamespace(shutdown=lambda: None),
        mcp_manager=SimpleNamespace(server_count=0, shutdown=lambda: None),
        permission_gate=SimpleNamespace(),
        model_name="test-model",
        event_emitter=lambda name, payload: events.append((name, payload)),
    )

    session.chat("hi")

    [completed] = [payload for name, payload in events if name == "session.chat.completed"]
    assert completed["outcome"] == outcome
    assert notice in completed["notice"]


@_UNANSWERED
def test_a_saved_conversation_says_how_each_turn_ended(
    reply: str, outcome: str, notice: str
) -> None:
    """BB-374: a reloaded page showed the marker, or nothing, where the reply should be."""
    saved = [{"role": "user", "content": "hi"}, {"role": "assistant", "content": reply}]
    control_plane = GatewayControlPlane(get_session_messages=lambda _session_id, _limit: saved)
    client = TestClient(create_gateway_app(control_plane))

    events = client.get("/sessions/old/events").json()["events"]

    text = "".join(
        event["payload"]["text"] for event in events if event["event_type"] == "text.stream.delta"
    )
    assert text == ("first half" if outcome == "cancelled" else "")
    completed = events[-1]["payload"]
    assert completed["outcome"] == outcome
    assert notice in completed["notice"]
