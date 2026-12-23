"""The record of accepted chat messages."""

from __future__ import annotations

import sqlite3
from contextlib import closing
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from hachi.integrations.messaging.inbox import Delivery, Interruption, MessageInbox


@pytest.fixture
def db_path(tmp_path: Path) -> Path:
    return tmp_path / "state" / "channels.db"


def test_a_message_is_new_only_once(db_path: Path) -> None:
    inbox = MessageInbox("telegram:1", db_path)

    first = inbox.accept("m1", "77")
    while_waiting = inbox.accept("m1", "77")
    inbox.start("m1")
    while_running = inbox.accept("m1", "77")
    inbox.finish("m1")
    afterwards = MessageInbox("telegram:1", db_path).accept("m1", "77")

    assert first is Delivery.NEW
    assert [while_waiting, while_running, afterwards] == [Delivery.REPEATED] * 3


def test_the_same_id_from_another_source_is_another_message(db_path: Path) -> None:
    MessageInbox("telegram:1", db_path).accept("m1", "77")

    assert MessageInbox("telegram:2", db_path).accept("m1", "77") is Delivery.NEW


@pytest.mark.parametrize("started", [True, False])
def test_a_message_of_a_stopped_run_was_interrupted(db_path: Path, started: bool) -> None:
    stopped = MessageInbox("telegram:1", db_path)
    stopped.accept("m1", "77")
    if started:
        stopped.start("m1")

    assert MessageInbox("telegram:1", db_path).accept("m1", "77") is Delivery.INTERRUPTED


def test_a_failed_message_counts_as_interrupted_in_the_same_run(db_path: Path) -> None:
    inbox = MessageInbox("inbound", db_path)
    inbox.accept("m1", "77")

    inbox.give_up("m1")

    assert inbox.accept("m1", "77") is Delivery.INTERRUPTED


def test_interruptions_are_grouped_by_sender_and_told_once(db_path: Path) -> None:
    stopped = MessageInbox("telegram:1", db_path)
    for message_id, sender in [("m1", "77"), ("m2", "78"), ("m3", "77"), ("m4", "79")]:
        stopped.accept(message_id, sender)
    stopped.start("m1")
    stopped.finish("m4")
    inbox = MessageInbox("telegram:1", db_path)
    inbox.accept("m5", "77")

    found = inbox.interruptions()
    inbox.settle(found[0])

    assert found == [Interruption("77", started=1, waiting=1), Interruption("78", waiting=1)]
    assert inbox.interruptions() == [Interruption("78", waiting=1)]
    assert MessageInbox("telegram:1", db_path).accept("m5", "77") is Delivery.INTERRUPTED


@pytest.mark.parametrize(
    ("interruption", "told", "not_told"),
    [
        (Interruption("77", started=1), "Part of it may already be done", "after that"),
        (Interruption("77", started=1, waiting=2), "It didn't start on what you sent after", "xx"),
        (Interruption("77", waiting=1), "nothing was done", "Part of it"),
    ],
    ids=["running", "running-and-waiting", "waiting"],
)
def test_a_notice_says_what_may_have_happened(
    interruption: Interruption, told: str, not_told: str
) -> None:
    notice = interruption.notice()

    assert told in notice
    assert not_told not in notice


def test_a_finished_message_leaves_no_sender_and_old_ones_are_deleted(db_path: Path) -> None:
    """The database must not become a list of who wrote to the user, and when."""
    inbox = MessageInbox("telegram:1", db_path)
    inbox.accept("old", "77")
    inbox.accept("m1", "77")
    inbox.finish("m1")
    long_ago = (datetime.now(UTC) - timedelta(days=15)).isoformat()
    with closing(sqlite3.connect(db_path)) as db, db:
        db.execute(
            "UPDATE accepted_messages SET accepted_at = ? WHERE message_id = 'old'", [long_ago]
        )

    inbox.accept("m2", "78")

    with closing(sqlite3.connect(db_path)) as db:
        rows = db.execute("SELECT message_id, sender_id FROM accepted_messages").fetchall()
    assert rows == [("m1", ""), ("m2", "78")]
