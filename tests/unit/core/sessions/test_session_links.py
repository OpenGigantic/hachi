"""Tests for the link between a gateway session and its saved conversation (BB-1439)."""

from __future__ import annotations

import sqlite3
from collections.abc import Iterator
from contextlib import closing
from pathlib import Path

import pytest

from hachi.core.sessions import ReopenedSession, SavedSession, SessionStore


@pytest.fixture
def store(tmp_path: Path) -> Iterator[SessionStore]:
    opened = SessionStore(db_path=str(tmp_path / "sessions.db"))
    yield opened
    opened.shutdown()


def test_a_database_from_before_the_link_is_upgraded_and_keeps_its_sessions(
    tmp_path: Path,
) -> None:
    path = tmp_path / "sessions.db"
    with closing(sqlite3.connect(path)) as conn:
        conn.executescript(
            "CREATE TABLE sessions (id TEXT PRIMARY KEY, started_at TEXT NOT NULL,"
            " ended_at TEXT, model TEXT, total_turns INTEGER DEFAULT 0, title TEXT,"
            " total_tokens INTEGER DEFAULT 0, total_cost_usd REAL DEFAULT 0.0,"
            " owner_token_hash TEXT);"
            "INSERT INTO sessions VALUES ('old', '2026-01-01T00:00:00+00:00', NULL, 'm', 1,"
            " 'A title', 120, 0.5, 'owner-digest');"
        )

    for _start in range(2):  # The second start finds the columns there already.
        store = SessionStore(db_path=str(path))
        found = store.links.find("old")
        store.shutdown()
        assert found == SavedSession("old", "old", "owner-digest", is_closed=False)

    store = SessionStore(db_path=str(path))
    reopened = store.links.reopen("old", "old", "new-model")
    store.shutdown()
    assert reopened == ReopenedSession(1, 120, 0.5, has_title=True, surface="api")


def test_both_ids_find_the_same_conversation(store: SessionStore) -> None:
    saved_id = store.start_session(model="m")
    store.links.link(saved_id, "gateway-id")
    store.set_session_owner(saved_id, "owner-digest")

    expected = SavedSession(saved_id, "gateway-id", "owner-digest", is_closed=False)
    assert store.links.find(saved_id) == expected
    assert store.links.find("gateway-id") == expected
    assert store.links.find("neither") is None


def test_each_run_of_a_conversation_has_a_higher_number(store: SessionStore) -> None:
    saved_id = store.start_session(model="m")
    runs = [store.links.link(saved_id, "gateway-id")]
    for _restart in range(2):
        reopened = store.links.reopen(saved_id, "gateway-id", "m")
        assert reopened is not None
        runs.append(reopened.run)
    assert runs == [1, 2, 3]


def _ended_at(store: SessionStore, saved_id: str) -> object:
    session = store.get_session(saved_id)
    assert session is not None
    return session["ended_at"]


def test_only_the_last_agent_of_a_conversation_ends_it(tmp_path: Path) -> None:
    """The agent before it stops later, when its turn is done (BB-1441)."""
    path = str(tmp_path / "sessions.db")
    before, after = SessionStore(db_path=path), SessionStore(db_path=path)
    saved_id = before.start_session(model="m")
    before.links.link(saved_id, "gateway-id")
    after.links.reopen(saved_id, "gateway-id", "m")

    before.end_session(saved_id)
    assert _ended_at(after, saved_id) is None
    after.end_session(saved_id)
    assert _ended_at(after, saved_id) is not None
    before.shutdown()
    after.shutdown()


def test_a_gateway_session_cannot_reopen_the_conversation_of_another(store: SessionStore) -> None:
    saved_id = store.start_session(model="m")
    store.links.link(saved_id, "gateway-id")
    store.end_session(saved_id)

    assert store.links.reopen(saved_id, "another-gateway-id", "m") is None
    assert store.links.reopen("no-such-row", "no-such-row", "m") is None
    assert store.get_recent_sessions() == []
    reopened = store.links.reopen(saved_id, "gateway-id", "m")
    assert reopened is not None
    assert reopened.run == 2


def test_a_gateway_session_has_one_conversation(store: SessionStore) -> None:
    first, second = store.start_session(), store.start_session()
    store.links.link(first, "gateway-id")
    store.links.link(second, "gateway-id")

    found = store.links.find("gateway-id")
    assert found is not None
    assert found.saved_id == second
    assert store.links.find(first) == SavedSession(first, first, None, is_closed=False)


def test_a_conversation_is_closed_once(store: SessionStore) -> None:
    saved_id = store.start_session()
    store.links.link(saved_id, "gateway-id")

    assert store.links.close(saved_id) is True
    assert store.links.close(saved_id) is False
    assert store.links.close("no-such-row") is False
    found = store.links.find("gateway-id")
    assert found is not None
    assert found.is_closed


def test_a_deleted_conversation_takes_its_link_with_it(store: SessionStore) -> None:
    saved_id = store.start_session()
    store.links.link(saved_id, "gateway-id")
    store.delete_session(saved_id)
    assert store.links.find("gateway-id") is None
