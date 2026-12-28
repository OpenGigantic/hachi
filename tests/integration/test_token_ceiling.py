"""A chat that reaches the ceiling on tokens can go on (BB-706).

The ceiling holds without any cap in the settings. It stops a task that goes on by itself,
so it counts what was used since a person last asked for something.
"""

from __future__ import annotations

from collections.abc import Callable, Iterator
from typing import Any

import pytest

from hachi.core.agent import ExecutionLoop
from tests.integration.gateway_restarts import Gateway, World, run_gateway
from tests.integration.test_woken_tasks import read_run, serve, suspend, wait_for, wake

_CEILING = 20_000


@pytest.fixture
def gateway(world: World, monkeypatch: pytest.MonkeyPatch) -> Iterator[Gateway]:
    monkeypatch.setattr(ExecutionLoop, "_TOKEN_SAFETY_CEILING", _CEILING)
    with run_gateway() as running:
        yield running


def test_a_long_chat_does_not_reach_the_ceiling(world: World, gateway: Gateway) -> None:
    session = gateway.open_session()
    world.model.tokens = _CEILING // 4  # Each turn uses half of the ceiling.

    turns = [gateway.post(session, f"message {n}").json() for n in range(5)]

    assert [turn["outcome"] for turn in turns] == ["finished"] * 5


def test_a_turn_at_the_ceiling_says_how_to_go_on(world: World, gateway: Gateway) -> None:
    session = gateway.open_session()
    world.model.tokens = _CEILING // 2  # The first step of the turn uses all of it.

    stopped = gateway.post(session, 'CALL {"name": "use_tools", "input": {"group": "files"}}')
    goes_on = gateway.post(session, "and now?")

    assert stopped.json()["outcome"] == "spending_limit"
    assert "20,000 tokens" in stopped.json()["notice"]
    assert "Send another message to go on" in stopped.json()["notice"]
    assert goes_on.json()["outcome"] == "finished"


def _save_a_setting(world: World, chat_tokens: int) -> dict[str, Any]:
    with serve(world) as gateway:
        _chat, run_id = _use_and_suspend(world, gateway, chat_tokens)
        gateway.runtime.update_permissions({"tier": "guided"})
        return _wake_and_wait(gateway, run_id)


def _let_it_rest(world: World, chat_tokens: int) -> dict[str, Any]:
    with pytest.MonkeyPatch.context() as patch:
        patch.setenv("HACHI_GATEWAY_MAX_SESSIONS", "1")
        with serve(world) as gateway:
            chat, run_id = _use_and_suspend(world, gateway, chat_tokens)
            gateway.open_session()
            assert chat not in gateway.runtime._agents
            return _wake_and_wait(gateway, run_id)


def _restart(world: World, chat_tokens: int) -> dict[str, Any]:
    with serve(world) as gateway:
        _chat, run_id = _use_and_suspend(world, gateway, chat_tokens)
    with serve(world) as gateway:
        return _wake_and_wait(gateway, run_id)


def _use_and_suspend(world: World, gateway: Gateway, chat_tokens: int) -> tuple[str, str]:
    """Use many tokens in a chat, and then let a small turn suspend a task in it."""
    chat = gateway.open_session()
    world.model.tokens = chat_tokens // 2
    gateway.say(chat, "a long story")
    world.model.tokens = 1_000
    return chat, suspend(gateway, chat)


def _wake_and_wait(gateway: Gateway, run_id: str) -> dict[str, Any]:
    wake(gateway, run_id)
    wait_for(lambda: _has_ended(read_run(gateway, run_id)), "the woken task ends")
    return read_run(gateway, run_id)


def _has_ended(run: dict[str, Any]) -> bool:
    return run["status"] == "completed" or run["detail"] != ""


NEW_AGENTS = pytest.mark.parametrize("start_another", [_save_a_setting, _let_it_rest, _restart])


@NEW_AGENTS
def test_a_woken_task_does_not_pay_for_what_the_chat_used_before(
    world: World,
    monkeypatch: pytest.MonkeyPatch,
    start_another: Callable[[World, int], dict[str, Any]],
) -> None:
    """A new agent counted all tokens of the chat, and named them as the task's (BB-711)."""
    monkeypatch.setattr(ExecutionLoop, "_TOKEN_SAFETY_CEILING", _CEILING)

    assert start_another(world, 5 * _CEILING)["status"] == "completed"


@NEW_AGENTS
def test_a_task_does_not_get_a_new_allowance_with_a_new_agent(
    world: World,
    monkeypatch: pytest.MonkeyPatch,
    start_another: Callable[[World, int], dict[str, Any]],
) -> None:
    """Otherwise a task that wakes itself goes on without an end."""
    # Enough for the first call, which can add 8,192, but not for one after 2,000 tokens.
    monkeypatch.setattr(ExecutionLoop, "_TOKEN_SAFETY_CEILING", 10_000)

    ended = start_another(world, 0)

    assert ended["status"] == "waiting"
    assert "It has used 2,000 tokens since your last message" in ended["detail"]
