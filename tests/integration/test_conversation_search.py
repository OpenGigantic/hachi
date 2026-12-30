"""BB-451: the search of the web UI finds what was said, not only titles."""

from __future__ import annotations

from collections.abc import Iterator
from typing import Any

import pytest

from hachi.core.config import get_hachi_paths
from hachi.core.sessions import SessionStore
from tests.integration.gateway_restarts import (
    OTHER_TOKEN,
    Gateway,
    World,
    first_run,
    run_gateway,
    sql,
)


@pytest.fixture
def gateway(world: World) -> Iterator[Gateway]:
    with run_gateway() as running:
        yield running


def _search(gateway: Gateway, query: str, **params: object) -> list[dict[str, Any]]:
    response = gateway.http.get("/sessions/search", params={"query": query, **params})
    assert response.status_code == 200, response.text
    return list(response.json()["results"])


def test_a_conversation_is_found_by_its_words_and_opens_by_the_id(gateway: Gateway) -> None:
    session_id = gateway.open_session()
    gateway.say(session_id, "Plan my holiday in Zanzibar with the children")
    gateway.say(gateway.open_session(), "Something else")

    for query in ("zanzibar", "ZANZ", "children zanzibar"):
        (match,) = _search(gateway, query)
        assert "Zanzibar" in match["excerpt"]
    messages = gateway.http.get(f"/sessions/{match['session_id']}/messages").json()["messages"]
    assert "Zanzibar" in str(messages[0]["content"])
    assert match["said_at"].startswith("20")


def test_each_conversation_is_listed_once_up_to_the_limit(gateway: Gateway) -> None:
    for _ in range(3):
        session_id = gateway.open_session()
        gateway.say(session_id, "The quokka is here")
        gateway.say(session_id, "The quokka is gone")

    assert len({match["session_id"] for match in _search(gateway, "quokka")}) == 3
    assert len(_search(gateway, "quokka", limit=2)) == 2
    assert _search(gateway, "wombat") == []
    assert _search(gateway, "  ") == []


def test_past_conversations_are_found_before_a_new_one_starts(world: World) -> None:
    ids = first_run("I moved to Reykjavik")

    with run_gateway() as gateway:
        (match,) = _search(gateway, "reykjavik")
        assert match["session_id"] == ids.saved
        assert gateway.runtime.boots == []


def test_the_conversations_of_another_token_stay_hidden(world: World) -> None:
    first_run("The password hint is walrus", token=OTHER_TOKEN)

    with run_gateway() as gateway:
        assert _search(gateway, "walrus") == []


def test_secrets_and_forgotten_messages_are_left_out(gateway: Gateway) -> None:
    session_id = gateway.open_session()
    secret = "sk-ant-api03-" + "a1B2c3D4" * 11
    gateway.say(session_id, f"My aardvark key is {secret}")
    assert _search(gateway, "aardvark")
    assert secret not in str(_search(gateway, "aardvark"))

    ((message_id, saved_id),) = sql(
        "SELECT id, session_id FROM messages WHERE role = 'user' AND content LIKE '%aardvark%'"
    )
    store = SessionStore(db_path=str(get_hachi_paths().sessions_db))
    try:
        store.turns.forget(saved_id, message_id)
    finally:
        store.shutdown()
    assert _search(gateway, "aardvark") == []
