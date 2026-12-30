"""SessionStore cuts a session's transcript back to just before one turn."""

from __future__ import annotations

import sqlite3
from pathlib import Path
from typing import Any

from hachi.core.memory import save_session_episode
from hachi.core.sessions import SessionStore


def _store(tmp_path: Path) -> tuple[SessionStore, str]:
    store = SessionStore(db_path=str(tmp_path / "sessions.db"))
    return store, store.start_session(model="test-model")


def _turn(store: SessionStore, session_id: str, turn_id: str, text: str) -> int:
    """Log one turn the way AgentSession does; return its user row id."""
    row_id = store.log_message(session_id, "user", text)
    store.log_message(session_id, "assistant", f"reply to {text}")
    store.turns.record_origin(session_id, surface="web", tools=[])
    store.log_interaction(
        session_id=session_id,
        turn_id=turn_id,
        user_input=text,
        agent_output=f"reply to {text}",
        tool_calls=[],
        memory_hits=[],
        model_used="test-model",
        token_cost=0.0,
        tokens=0,
    )
    return row_id


def _contents(store: SessionStore, session_id: str) -> list[str]:
    return [row["content"] for row in store.get_session_messages(session_id)]


def test_log_message_returns_the_new_row_id(tmp_path: Path) -> None:
    store, session_id = _store(tmp_path)

    first = store.log_message(session_id, "user", "hello")
    second = store.log_message(session_id, "assistant", "hi")

    assert isinstance(first, int)
    assert second == first + 1


def test_rewind_removes_the_turn_and_everything_after_it(tmp_path: Path) -> None:
    store, session_id = _store(tmp_path)
    _turn(store, session_id, "aaaa0001", "q1")
    q2_row = _turn(store, session_id, "aaaa0002", "q2")
    _turn(store, session_id, "aaaa0003", "q3")

    remaining = store.rewind_transcript(
        session_id,
        first_message_id=q2_row,
        turn_ids=["aaaa0002", "aaaa0003"],
        rewound_at="2026-12-23T12:00:00+00:00",
    )

    assert remaining == 2
    assert _contents(store, session_id) == ["q1", "reply to q1"]


def test_rewind_keeps_rows_written_just_before_it(tmp_path: Path) -> None:
    db = tmp_path / "sessions.db"
    store = SessionStore(db_path=str(db))
    session_id = store.start_session(model="test-model")
    _turn(store, session_id, "aaaa0001", "q1")  # not committed yet: commits are batched
    q2_row = _turn(store, session_id, "aaaa0002", "q2")

    store.rewind_transcript(
        session_id, first_message_id=q2_row, turn_ids=["aaaa0002"], rewound_at="now"
    )
    store.shutdown()

    reopened = SessionStore(db_path=str(db))
    assert _contents(reopened, session_id) == ["q1", "reply to q1"]


def test_rewind_marks_the_removed_turns_in_the_audit_log(tmp_path: Path) -> None:
    store, session_id = _store(tmp_path)
    _turn(store, session_id, "aaaa0001", "q1")
    q2_row = _turn(store, session_id, "aaaa0002", "q2")

    store.rewind_transcript(
        session_id, first_message_id=q2_row, turn_ids=["aaaa0002"], rewound_at="2026-12-23"
    )

    rows = {row["turn_id"]: row for row in store.get_interactions(session_id=session_id)}
    assert rows["aaaa0001"]["rewound_at"] is None
    assert rows["aaaa0002"]["rewound_at"] == "2026-12-23"
    assert rows["aaaa0002"]["user_input"] == "q2"


def test_rewind_leaves_other_sessions_alone(tmp_path: Path) -> None:
    store, session_id = _store(tmp_path)
    other = store.start_session(model="test-model")
    _turn(store, other, "bbbb0001", "other question")
    q1_row = _turn(store, session_id, "aaaa0001", "q1")

    store.rewind_transcript(
        session_id, first_message_id=q1_row, turn_ids=["aaaa0001"], rewound_at="now"
    )

    assert _contents(store, other) == ["other question", "reply to other question"]


def test_messages_before_returns_the_conversation_up_to_a_row(tmp_path: Path) -> None:
    store, session_id = _store(tmp_path)
    _turn(store, session_id, "aaaa0001", "q1")
    _turn(store, session_id, "aaaa0002", "q2")
    q3_row = _turn(store, session_id, "aaaa0003", "q3")

    earlier = store.messages_before(session_id, q3_row, limit=3)

    assert earlier == [
        ("assistant", "reply to q1"),
        ("user", "q2"),
        ("assistant", "reply to q2"),
    ]


def test_an_existing_database_gains_the_rewound_column(tmp_path: Path) -> None:
    db = tmp_path / "old.db"
    with sqlite3.connect(db) as conn:
        conn.execute(
            "CREATE TABLE interaction_log (id TEXT PRIMARY KEY, session_id TEXT NOT NULL, "
            "turn_id TEXT, ts TEXT NOT NULL, user_input TEXT, agent_output TEXT, "
            "tool_calls TEXT, memory_hits TEXT, model_used TEXT, token_cost REAL, "
            "tokens INTEGER, rating TEXT, notes TEXT)"
        )
        conn.execute(
            "INSERT INTO interaction_log (id, session_id, turn_id, ts, user_input) "
            "VALUES ('row-1', 'old-session', 'aaaa0001', '2026-01-01', 'old question')"
        )

    store = SessionStore(db_path=str(db))

    (row,) = store.get_interactions(session_id="old-session")
    assert row["user_input"] == "old question"
    assert row["rewound_at"] is None


class _EpisodeProvider:
    """Memory provider double that records the episode it is asked to save."""

    def __init__(self) -> None:
        self.saved: list[str] = []

    def save_episode(self, _session_id: str, summary: str) -> str:
        self.saved.append(summary)
        return "episode-1"


def test_an_episode_leaves_out_rewound_turns(tmp_path: Path) -> None:
    store, session_id = _store(tmp_path)
    _turn(store, session_id, "aaaa0001", "plan the trip to Lisbon")
    q2_row = _turn(store, session_id, "aaaa0002", "book the hotel in Porto")
    store.rewind_transcript(
        session_id, first_message_id=q2_row, turn_ids=["aaaa0002"], rewound_at="now"
    )
    provider: Any = _EpisodeProvider()

    save_session_episode(provider, store, session_id)

    (summary,) = provider.saved
    assert "Lisbon" in summary
    assert "Porto" not in summary
