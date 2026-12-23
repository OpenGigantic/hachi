"""A task with many steps finishes as it was asked, also late in a conversation (BB-466)."""

from __future__ import annotations

from pathlib import Path

from tests.integration.gateway_restarts import run_gateway
from tests.integration.model_server import ModelServer, configure

REQUEST = "Look up these 25 things, one after the other, and answer with MARZIPAN."


def test_a_task_with_25_steps_finishes_and_never_loses_the_request(
    isolated_hachi_home: Path, decoy: ModelServer, chosen: ModelServer
) -> None:
    configure(chosen, "openai-compatible", "gpt-4o")
    with run_gateway() as gateway:
        session_id = gateway.open_session()
        gateway.say(session_id, "Please answer with just: ready")
        chosen.calls = [
            {"name": "core_search_sessions", "input": {"query": f"thing {number}"}}
            for number in range(25)
        ]
        chosen.answer = "MARZIPAN"

        answer = gateway.say(session_id, REQUEST)

    assert answer == "MARZIPAN"
    steps = [r["body"] for r in chosen.requests if r["stream"]][1:]
    assert len(steps) == 26
    assert all(REQUEST in body for body in steps)
