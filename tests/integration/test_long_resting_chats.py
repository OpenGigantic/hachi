"""A long chat that rested, or that a restart ended, knows as much as one that stayed open."""

from __future__ import annotations

import pytest

from tests.integration.gateway_restarts import Gateway, World, run_gateway

_RULE = "Always answer in Tamil, and never touch the folder QX-7714."


def _have_a_long_chat(gateway: Gateway, steps: int) -> str:
    chat = gateway.open_session()
    gateway.say(chat, _RULE)
    for number in range(steps):
        gateway.say(chat, f"step {number}")
    return chat


def test_a_chat_of_some_dozen_messages_comes_back_whole(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Only its last 40 messages came back (BB-710)."""
    monkeypatch.setenv("HACHI_GATEWAY_MAX_SESSIONS", "1")
    with run_gateway() as gateway:
        chat = _have_a_long_chat(gateway, steps=30)
        gateway.open_chats(1)
        assert chat not in gateway.runtime._agents

        gateway.say(chat, "Please go on")

    steps = [f"step {number}" for number in range(30)]
    assert world.model.user_texts() == [_RULE, *steps, "Please go on"]
    assert len(world.model.reply_texts()) == 31


def test_a_chat_that_is_longer_than_its_window_keeps_its_beginning_and_its_end(
    world: World,
) -> None:
    with run_gateway() as gateway:
        chat = _have_a_long_chat(gateway, steps=130)
    with run_gateway() as gateway:
        gateway.say(chat, "Please go on")

    said = world.model.user_texts()
    assert said[0] == _RULE
    assert said[-2:] == ["step 129", "Please go on"]
    assert "step 129" in said
    [checkpoint] = [text for text in said if "CONTEXT CHECKPOINT" in text]
    assert "[USER] step 20\n" in checkpoint
    assert len(world.model.requests[-1]) < 200
