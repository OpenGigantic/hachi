"""Tests for conversation forking via SessionStore and POST /sessions/{id}/fork."""

from __future__ import annotations

import hashlib
from typing import TYPE_CHECKING

import pytest
from fastapi.testclient import TestClient

from hachi.core.sessions import SessionStore
from hachi.gateway.control_plane import GatewayControlPlane
from hachi.gateway.fastapi_app import create_gateway_app

if TYPE_CHECKING:
    from pathlib import Path


def _seed_two_turn_session(
    store: SessionStore,
    *,
    owner_token_hash: str | None = None,
    title: str = "Launch planning",
) -> str:
    session_id = store.start_session(model="test-model")
    store.set_session_title(session_id, title)
    if owner_token_hash is not None:
        store.set_session_owner(session_id, owner_token_hash)

    store.log_message(session_id, "user", "Draft launch checklist")
    store.log_message(session_id, "assistant", "Here is the checklist.", model="test-model")
    store.flush_sync()
    store.turns.names.name_newest(session_id, "aaaa0001")

    store.log_message(session_id, "user", "Now write the announcement")
    store.log_message(session_id, "assistant", "Announcement draft.", model="test-model")
    store.flush_sync()
    store.turns.names.name_newest(session_id, "aaaa0002")
    return session_id


def _make_client(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    *,
    auth_token: str | None = None,
) -> tuple[TestClient, SessionStore, GatewayControlPlane]:
    store = SessionStore(db_path=str(tmp_path / "sessions.db"))
    monkeypatch.setattr("hachi.gateway.routes.session_fork.resolve_session_store", lambda: store)
    monkeypatch.setattr("hachi.gateway.routes.sessions.resolve_session_store", lambda: store)
    control_plane = GatewayControlPlane()
    app = create_gateway_app(
        control_plane,
        auth_token=auth_token,
        allow_unauthenticated=auth_token is None,
    )
    return TestClient(app), store, control_plane


def test_fork_up_to_first_turn_copies_only_prefix_and_keeps_source_intact(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client, store, _ = _make_client(tmp_path, monkeypatch)
    source_id = _seed_two_turn_session(store)

    response = client.post(f"/sessions/{source_id}/fork", json={"up_to_turn_id": "aaaa0001"})
    assert response.status_code == 200
    body = response.json()
    fork_id = body["session_id"]

    assert fork_id != source_id
    assert body["source_session_id"] == source_id
    assert body["title"] == "Fork: Launch planning"
    assert body["message_count"] == 2
    assert body["turn_count"] == 1

    forked_messages = store.turns.names.read_messages(fork_id, limit=50, opening=0)
    assert [(m["role"], m["content"], m["turn_id"]) for m in forked_messages] == [
        ("user", "Draft launch checklist", "aaaa0001"),
        ("assistant", "Here is the checklist.", "aaaa0001"),
    ]

    # Source session remains untouched.
    source_messages = store.turns.names.read_messages(source_id, limit=50, opening=0)
    assert len(source_messages) == 4


def test_fork_without_turn_id_copies_entire_conversation_with_custom_title(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client, store, _ = _make_client(tmp_path, monkeypatch)
    source_id = _seed_two_turn_session(store)

    response = client.post(
        f"/sessions/{source_id}/fork",
        json={"title": "Alternate angle"},
    )
    assert response.status_code == 200
    body = response.json()
    assert body["title"] == "Alternate angle"
    assert body["message_count"] == 4
    assert body["turn_count"] == 2


def test_fork_returns_404_for_missing_session_or_turn(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client, store, _ = _make_client(tmp_path, monkeypatch)
    source_id = _seed_two_turn_session(store)

    missing_session = client.post("/sessions/nonexistent/fork", json={})
    assert missing_session.status_code == 404

    missing_turn = client.post(f"/sessions/{source_id}/fork", json={"up_to_turn_id": "deadbeef"})
    assert missing_turn.status_code == 404


def test_fork_enforces_session_ownership_and_stamps_caller_owner(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    token_a = "tok-alpha-12345"
    token_b = "tok-beta-67890"
    hash_a = hashlib.sha256(token_a.encode()).hexdigest()

    client_a, store, control_plane = _make_client(tmp_path, monkeypatch, auth_token=token_a)
    client_b = TestClient(create_gateway_app(control_plane, auth_token=token_b))

    source_id = _seed_two_turn_session(store, owner_token_hash=hash_a)
    control_plane.set_session_owner(source_id, hash_a)

    forbidden = client_b.post(
        f"/sessions/{source_id}/fork",
        json={"up_to_turn_id": "aaaa0001"},
        headers={"Authorization": f"Bearer {token_b}"},
    )
    assert forbidden.status_code in (403, 404)

    allowed = client_a.post(
        f"/sessions/{source_id}/fork",
        json={"up_to_turn_id": "aaaa0001"},
        headers={"Authorization": f"Bearer {token_a}"},
    )
    assert allowed.status_code == 200
    fork_id = allowed.json()["session_id"]
    assert store.get_session_owner(fork_id) == hash_a
    assert control_plane.get_session_owner(fork_id) == hash_a
