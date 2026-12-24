"""A chat that reaches the ceiling on tokens can go on (BB-706).

The ceiling holds without any cap in the settings. It stops a task that goes on by itself,
so it counts what was used since a person last asked for something.
"""

from __future__ import annotations

from collections.abc import Iterator

import pytest

from hachi.core.agent import ExecutionLoop
from tests.integration.gateway_restarts import Gateway, World, run_gateway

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
