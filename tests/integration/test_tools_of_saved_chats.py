"""A saved conversation still says which tools each answer used (BB-642)."""

from __future__ import annotations

from collections.abc import Callable

import pytest

from hachi.core.sessions import SessionStore
from hachi.gateway.control_plane import GatewayControlPlane
from hachi.gateway.orchestrator import AgentSession
from tests.integration.model_server import ModelServer, configure

_CALLS = [
    {"name": "read_file", "input": {"path": "harbor.txt"}},
    {"name": "list_schedules", "input": {}},
]


@pytest.mark.usefixtures("decoy")
def test_a_saved_conversation_shows_the_tools_of_each_answer(
    chosen: ModelServer, boot: Callable[[], AgentSession]
) -> None:
    configure(chosen)
    session = boot()
    session.chat("Hello.")
    chosen.calls = list(_CALLS)
    session.chat("What do you know about the harbor?")
    saved_id = session._session_id or ""
    session.shutdown()

    store = SessionStore()
    plane = GatewayControlPlane(get_session_messages=store.get_session_messages)
    events = plane.read_session_events(saved_id)["events"]
    store.shutdown()

    assert [event["event_type"] for event in events] == [
        "session.turn.started",
        "text.stream.delta",
        "session.chat.completed",
        "session.turn.started",
        "tool.call.completed",
        "tool.call.completed",
        "text.stream.delta",
        "session.chat.completed",
    ]
    tools = [event for event in events if event["event_type"] == "tool.call.completed"]
    assert [event["payload"]["name"] for event in tools] == ["read_file", "list_schedules"]
    assert {event["turn_id"] for event in tools} == {events[-1]["turn_id"]}
    assert [event["sequence"] for event in events] == list(range(1, 9))
