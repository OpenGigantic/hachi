"""The background turns of a channel: how many run, and what happens when one can't."""

from __future__ import annotations

import threading
from pathlib import Path

import pytest

from hachi.channels import ChannelRouter, ChannelTurns, InboundMessage, OutboundMessage
from hachi.channels.turns import MAX_PARALLEL_TURNS
from hachi.integrations.messaging.inbox import MessageInbox

_WAIT_SECONDS = 5.0


class _Chat:
    """An adapter that keeps what it sends, and fails while ``down`` is set."""

    name = "chat"

    def __init__(self) -> None:
        self.sent: list[tuple[str, str]] = []
        self.down = False
        self._changed = threading.Condition()

    def poll_once(self) -> list[InboundMessage]:
        return []

    def send(self, message: OutboundMessage) -> None:
        if self.down:
            raise ConnectionError("the chat service is down")
        with self._changed:
            self.sent.append((message.recipient_id, message.text))
            self._changed.notify_all()

    def wait_for(self, count: int) -> None:
        with self._changed:
            assert self._changed.wait_for(lambda: len(self.sent) >= count, _WAIT_SECONDS)


def _message(sender: str, text: str = "hi", message_id: str = "") -> InboundMessage:
    return InboundMessage("chat", sender, text, message_id=message_id)


def _open_router(runner: object) -> ChannelRouter:
    return ChannelRouter(runner, allow_all_when_no_allowlist=True)  # type: ignore[arg-type]


@pytest.fixture
def db_path(tmp_path: Path) -> Path:
    return tmp_path / "channels.db"


def test_only_a_few_turns_run_at_the_same_time(db_path: Path) -> None:
    release = threading.Event()
    all_busy = threading.Barrier(MAX_PARALLEL_TURNS + 1)
    running: list[str] = []

    def runner(session: str, _text: str) -> str:
        running.append(session)
        if not release.is_set():
            all_busy.wait(_WAIT_SECONDS)
            release.wait(_WAIT_SECONDS)
        return "done"

    chat = _Chat()
    turns = ChannelTurns(chat, _open_router(runner), MessageInbox("chat", db_path), pytest.fail)
    turns.start()
    for sender in range(MAX_PARALLEL_TURNS + 2):
        turns.dispatch(_message(str(sender)))
    all_busy.wait(_WAIT_SECONDS)
    running_at_once = len(running)
    release.set()
    chat.wait_for(MAX_PARALLEL_TURNS + 2)
    turns.stop(lambda: None)

    assert running_at_once == MAX_PARALLEL_TURNS
    assert len(running) == MAX_PARALLEL_TURNS + 2


def test_an_answer_that_was_not_sent_is_reported_at_the_next_start(db_path: Path) -> None:
    chat, failed = _Chat(), threading.Event()
    chat.down = True
    turns = ChannelTurns(
        chat,
        _open_router(lambda _session, _text: "the answer"),
        MessageInbox("chat", db_path),
        lambda _error: failed.set(),
    )
    turns.start()
    turns.dispatch(_message("77", message_id="m1"))
    assert failed.wait(_WAIT_SECONDS)
    turns.stop(lambda: None)
    chat.down = False

    again = ChannelTurns(
        chat, _open_router(lambda *_: "again"), MessageInbox("chat", db_path), pytest.fail
    )
    again.start()
    chat.wait_for(1)
    again.dispatch(_message("77", message_id="m1"))
    again.stop(lambda: None)

    [(recipient, text)] = chat.sent
    assert recipient == "77"
    assert "Your last request was interrupted" in text


def test_a_message_that_cannot_be_recorded_gets_an_answer_and_no_turn(tmp_path: Path) -> None:
    not_a_database = tmp_path / "channels.db"
    not_a_database.write_bytes(b"not a database, and long enough to be read as one" * 100)
    inbox = MessageInbox("chat", not_a_database)
    turns = ChannelTurns(_Chat(), _open_router(pytest.fail), inbox, pytest.fail)

    reply = turns.dispatch(_message("77", message_id="m1"))

    assert reply is not None
    assert "didn't start on it" in reply.text


def test_a_stop_interrupts_the_running_turn_and_leaves_the_waiting_one(db_path: Path) -> None:
    started, interrupted = threading.Event(), threading.Event()

    def runner(_session: str, _text: str) -> str:
        started.set()
        interrupted.wait(_WAIT_SECONDS)
        return "[CANCELLED]"

    chat = _Chat()
    turns = ChannelTurns(chat, _open_router(runner), MessageInbox("chat", db_path), pytest.fail)
    turns.start()
    turns.dispatch(_message("77", "first"))
    turns.dispatch(_message("77", "second"))
    assert started.wait(_WAIT_SECONDS)

    turns.stop(interrupted.set)

    [(_, text)] = chat.sent
    assert text.startswith("The task was stopped before it was finished.")
    [left] = MessageInbox("chat", db_path).interruptions()
    assert (left.started, left.waiting) == (0, 1)
