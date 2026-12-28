"""BB-587: a chat bot that stops ends every turn, also one whose agent is still starting."""

from __future__ import annotations

import threading
from concurrent.futures import ThreadPoolExecutor

import pytest

from hachi.channels.runner import GatewaySessionRunner
from hachi.gateway.orchestrator import AgentSession, boot_agent
from tests.integration.gateway_restarts import sql
from tests.integration.model_server import ModelServer, configure


@pytest.mark.parametrize("stop_when", ["starting", "started"])
def test_a_stop_before_the_first_turn_pays_for_nothing(
    decoy: ModelServer, chosen: ModelServer, stop_when: str
) -> None:
    """The stop forgot an agent without a turn, whose first message then got a paid answer."""
    configure(chosen, "openai-compatible", "own-model")
    is_starting, may_go_on = threading.Event(), threading.Event()

    def _boot() -> AgentSession:
        agent = boot_agent() if stop_when == "started" else None
        is_starting.set()
        assert may_go_on.wait(timeout=20)
        return agent or boot_agent()

    runner = GatewaySessionRunner(_boot)
    with ThreadPoolExecutor() as threads:
        turn = threads.submit(runner, "telegram:77", "Deploy on Thursdays.")
        assert is_starting.wait(timeout=20)
        runner.interrupt()
        may_go_on.set()
        answer = turn.result(timeout=20)
        runner.shutdown()

    assert answer.startswith("[CANCELLED]")
    assert chosen.requests == []
    assert ("Deploy on Thursdays.",) in sql("SELECT content FROM messages WHERE role = 'user'")
