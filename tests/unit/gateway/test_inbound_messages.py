"""The generic inbound route runs a turn once for each message id."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from hachi.core.config import get_hachi_paths
from hachi.gateway.control_plane import GatewayControlPlane
from hachi.gateway.fastapi_app import create_gateway_app

pytestmark = pytest.mark.usefixtures("isolated_hachi_home")

_MESSAGE = {"sender_id": "U1", "text": "pay the bill", "message_id": "Ev1"}


def _client(turn: Callable[[], str]) -> TestClient:
    plane = GatewayControlPlane(on_chat=lambda _session, _prompt, **_turn: turn())
    app = create_gateway_app(plane)
    return TestClient(app, raise_server_exceptions=False)


class _Turns:
    """Counts the turns, and answers or fails as told."""

    def __init__(self, reply: str | Exception = "done") -> None:
        self.count = 0
        self._reply = reply

    def __call__(self) -> str:
        self.count += 1
        if isinstance(self._reply, Exception):
            raise self._reply
        return self._reply


def test_a_repeated_message_id_runs_no_second_turn() -> None:
    """BB-426: Slack repeats an event after 3 seconds, and each one ran a turn."""
    turns = _Turns()
    with _client(turns) as client:
        first = client.post("/channels/slack/inbound", json=_MESSAGE).json()
        second = client.post("/channels/slack/inbound", json=_MESSAGE).json()
    with _client(turns) as restarted:
        third = restarted.post("/channels/slack/inbound", json=_MESSAGE).json()

    assert turns.count == 1
    assert first == {
        "channel": "slack",
        "recipient_id": "U1",
        "reply": "done",
        "duplicate": False,
    }
    assert second == third == {**first, "reply": "", "duplicate": True}


def test_the_same_id_in_another_channel_is_another_message() -> None:
    turns = _Turns()
    with _client(turns) as client:
        client.post("/channels/slack/inbound", json=_MESSAGE)
        client.post("/channels/discord/inbound", json=_MESSAGE)

    assert turns.count == 2


def test_a_message_without_an_id_runs_each_time() -> None:
    turns = _Turns()
    message = {"sender_id": "U1", "text": "hi"}
    with _client(turns) as client:
        client.post("/channels/slack/inbound", json=message)
        client.post("/channels/slack/inbound", json=message)

    assert turns.count == 2


def test_a_failed_turn_is_not_repeated_but_explained() -> None:
    """BB-428: the failed turn may have paid the bill already."""
    turns = _Turns(RuntimeError("the model is gone"))
    with _client(turns) as client:
        first = client.post("/channels/slack/inbound", json=_MESSAGE)
        second = client.post("/channels/slack/inbound", json=_MESSAGE)

    assert turns.count == 1
    assert first.status_code == 500
    assert second.json()["duplicate"] is True
    assert "Your last request was interrupted" in second.json()["reply"]


def test_an_empty_answer_is_explained() -> None:
    """BB-429: the reply was empty, and Slack and Discord reject an empty message."""
    with _client(_Turns("")) as client:
        body = client.post("/channels/slack/inbound", json=_MESSAGE).json()

    assert body["reply"].startswith("The model sent an empty reply.")


def test_a_message_id_that_cannot_be_saved_starts_no_turn() -> None:
    database: Path = get_hachi_paths().channels_db
    database.parent.mkdir(parents=True, exist_ok=True)
    database.write_bytes(b"not a database, and long enough to be read as one" * 100)
    turns = _Turns()
    with _client(turns) as client:
        response = client.post("/channels/slack/inbound", json=_MESSAGE)

    assert response.status_code == 503
    assert turns.count == 0
