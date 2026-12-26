"""An earlier message can be edited in a chat that another agent carries on (BB-1105).

Hachi starts a new agent for a saved conversation after a restart, and after the chat was
quiet for a while.
"""

from __future__ import annotations

import httpx
import pytest

from tests.integration.gateway_restarts import Gateway, World, run_gateway, sql

_FIRST, _SECOND, _THIRD = "a cat", "a dog", "a fox"


def _edit(gateway: Gateway, chat: str, turn: str, text: str) -> httpx.Response:
    body = {"prompt": text, "rewind_to_turn_id": turn}
    return gateway.http.post(f"/sessions/{chat}/messages", json=body)


def _read(gateway: Gateway, chat: str, field: str) -> list[str]:
    """Return a field of each message of the user, as the web app reads them."""
    messages = gateway.http.get(f"/sessions/{chat}/messages").json()["messages"]
    return [message[field] for message in messages if message["role"] == "user"]


def _turns(gateway: Gateway, chat: str) -> list[str]:
    return _read(gateway, chat, "turn_id")


def _said(gateway: Gateway, chat: str) -> list[str]:
    return _read(gateway, chat, "content")


def _start_chat() -> str:
    with run_gateway() as gateway:
        chat = gateway.open_session()
        for text in (_FIRST, _SECOND, _THIRD):
            gateway.say(chat, text)
    return chat


def test_an_earlier_message_can_be_edited_after_a_restart(world: World) -> None:
    chat = _start_chat()
    with run_gateway() as gateway:
        _, second, _ = _turns(gateway, chat)

        answer = _edit(gateway, chat, second, "a horse")

        assert answer.status_code == 200, answer.text
        assert answer.json()["response"] == "RESULT a horse"
        assert _said(gateway, chat) == [_FIRST, "a horse"]
        assert world.model.user_texts() == [_FIRST, "a horse"]


def test_the_first_message_can_be_edited_after_a_restart(world: World) -> None:
    chat = _start_chat()
    with run_gateway() as gateway:
        _edit(gateway, chat, _turns(gateway, chat)[0], "a horse").raise_for_status()

        assert _said(gateway, chat) == ["a horse"]
        assert world.model.user_texts() == ["a horse"]


def test_an_edit_after_new_messages_removes_these_too(world: World) -> None:
    chat = _start_chat()
    with run_gateway() as gateway:
        for text in ("a hen", "a pig", "a cow"):
            gateway.say(chat, text)
        turns = _turns(gateway, chat)
        _edit(gateway, chat, turns[2], "a horse").raise_for_status()

        assert _said(gateway, chat) == [_FIRST, _SECOND, "a horse"]
        gone = _edit(gateway, chat, turns[4], "a goat")
        assert _said(gateway, chat) == [_FIRST, _SECOND, "a horse", "a goat"], gone.text
        assert world.model.user_texts() == [_FIRST, _SECOND, "a horse", "a goat"]


def test_an_earlier_message_can_be_edited_after_the_chat_was_quiet(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("HACHI_GATEWAY_MAX_SESSIONS", "1")
    with run_gateway() as gateway:
        chat = gateway.open_session()
        gateway.say(chat, _FIRST)
        gateway.say(chat, _SECOND)
        turns = _turns(gateway, chat)
        gateway.open_chats(1)
        assert chat not in gateway.runtime._agents

        _edit(gateway, chat, turns[1], "a horse").raise_for_status()

        assert _said(gateway, chat) == [_FIRST, "a horse"]
        assert world.model.user_texts() == [_FIRST, "a horse"]


def test_an_edit_that_failed_can_be_sent_again_after_a_restart(world: World) -> None:
    with run_gateway() as gateway:
        chat = gateway.open_session()
        gateway.say(chat, _FIRST)
        gateway.say(chat, _SECOND)
        second = _turns(gateway, chat)[1]
        world.model.fails = True
        assert _edit(gateway, chat, second, "a horse").status_code >= 400
        world.model.fails = False
    with run_gateway() as gateway:
        _edit(gateway, chat, second, "a horse").raise_for_status()

        assert _said(gateway, chat)[0] == _FIRST
        assert _said(gateway, chat)[-1] == "a horse"
        assert _SECOND not in _said(gateway, chat)


@pytest.mark.usefixtures("world")
def test_a_message_of_another_chat_is_refused_and_nothing_changes() -> None:
    chat, other = _start_chat(), _start_chat()
    with run_gateway() as gateway:
        answer = _edit(gateway, chat, _turns(gateway, other)[1], "a horse")

        assert (answer.status_code, answer.json()["code"]) == (409, "turn_not_found")
        for each in (chat, other):
            assert _said(gateway, each) == [_FIRST, _SECOND, _THIRD]


@pytest.mark.usefixtures("world")
def test_the_removed_turns_are_marked_in_the_log() -> None:
    chat = _start_chat()
    with run_gateway() as gateway:
        turns = _turns(gateway, chat)
        _edit(gateway, chat, turns[1], "a horse").raise_for_status()

    removed = sql("SELECT turn_id FROM interaction_log WHERE rewound_at IS NOT NULL")
    assert {turn for (turn,) in removed} == {turns[1], turns[2]}
