"""What a session spends after its last turn still counts (BB-1436)."""

from __future__ import annotations

import json
import threading
import time
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

import httpx
import pytest

from hachi.core.llm import ToolCall
from hachi.core.sessions import SessionStore
from hachi.gateway.orchestrator import AgentSession
from tests.integration.gateway_restarts import sql
from tests.integration.model_server import ModelServer, configure
from tests.integration.test_background_spending import (
    PRICE_OF_A_CALL,
    PRICED,
    _finish_jobs,
    _spent_today,
)
from tests.integration.test_chat_provider import MAY_READ, _use_tool, image  # noqa: F401

Boot = Callable[[], AgentSession]
TASK = "Compare the two offers."


@pytest.fixture
def let_it_answer(chosen: ModelServer, monkeypatch: pytest.MonkeyPatch) -> threading.Event:
    """The server answers the sub-agent's call only once this event is set."""
    event = threading.Event()
    keep = chosen.keep

    def _keep(request: dict[str, Any]) -> None:
        keep(request)
        if TASK in request["body"]:
            event.wait(30)

    monkeypatch.setattr(chosen, "keep", _keep)
    return event


def _delegate_without_waiting(session: AgentSession) -> str:
    """Start a sub-agent that is still running when its time is up, and return its status."""
    arguments = {"tasks": [{"role": "researcher", "task": TASK}], "timeout_sec": 1}
    call = ToolCall(id="t1", name="delegate_parallel_tasks", input=arguments)
    status: str = json.loads(str(session.loop.registry.execute(call)))["results"][0]["status"]
    return status


def _wait_until_spent(usd: float) -> None:
    deadline = time.monotonic() + 20
    while _spent_today() < usd - 1e-9 and time.monotonic() < deadline:
        time.sleep(0.05)
    assert _spent_today() == pytest.approx(usd)


def test_a_sub_agent_that_finishes_after_the_last_turn_counts_once(
    decoy: ModelServer, chosen: ModelServer, boot: Boot, let_it_answer: threading.Event
) -> None:
    """BB-1436: the ledger got a session's spend only when a turn ended."""
    configure(chosen, *PRICED)
    session = boot()
    session.chat("hello")  # too short to be read for facts
    _finish_jobs()

    assert _delegate_without_waiting(session) == "timeout"
    let_it_answer.set()

    # The turn, the title, and the sub-agent, while the session is still open.
    _wait_until_spent(3 * PRICE_OF_A_CALL)
    session.shutdown()
    assert _spent_today() == pytest.approx(3 * PRICE_OF_A_CALL)


def test_a_sub_agent_that_outlives_its_session_counts(
    decoy: ModelServer, chosen: ModelServer, boot: Boot, let_it_answer: threading.Event
) -> None:
    configure(chosen, "anthropic", "claude-haiku-4-5")
    session = boot()
    session.chat("hello")  # too short to be read for facts
    _finish_jobs()
    total = _spent_today() + 0.0006  # 1,000 tokens each way on claude-haiku-5-5

    assert _delegate_without_waiting(session) == "timeout"
    session.shutdown()
    let_it_answer.set()

    _wait_until_spent(total)
    store = SessionStore()
    [saved] = store.get_recent_sessions(limit=1)
    store.shutdown()
    assert saved["total_cost_usd"] == pytest.approx(total)


def test_the_call_of_a_sub_agent_that_a_stop_ended_counts(
    decoy: ModelServer, chosen: ModelServer, boot: Boot, let_it_answer: threading.Event
) -> None:
    """BB-586: the sub-agent notes its cost a moment later than the turn and the session end."""
    configure(chosen, *PRICED)
    chosen.calls = [
        {"name": "use_tools", "input": {"group": "delegation"}},
        {"name": "delegate_task", "input": {"role": "researcher", "task": TASK}},
    ]
    session = boot()
    with ThreadPoolExecutor() as threads:
        turn = threads.submit(session.chat, "Ask somebody else.")
        chosen.wait_for(TASK)

        session.shutdown()

        assert turn.result(timeout=20).startswith("[CANCELLED]")
    deadline = time.monotonic() + 10
    while _spent_today() <= 2 * PRICE_OF_A_CALL and time.monotonic() < deadline:
        time.sleep(0.05)
    spent = _spent_today()
    let_it_answer.set()
    assert spent > 2 * PRICE_OF_A_CALL  # The two calls of the main agent had an answer.
    [(in_session,)] = sql("SELECT total_cost_usd FROM sessions")
    assert in_session == pytest.approx(spent)


def test_what_a_tool_spends_after_the_last_turn_counts_when_the_session_ends(
    decoy: ModelServer,
    chosen: ModelServer,
    boot: Boot,
    image: Path,  # noqa: F811
) -> None:
    """A tool that takes too long is left running, and can pay after its turn is over."""
    second = (
        '[routing.capabilities]\nvision = ["gpt-4o"]\n'
        '[providers.second]\nkind = "openai-compatible"\nmodel = "gpt-4o"\n'
        f'base_url = "{chosen.url}/v1"\napi_key_env = "CHOSEN_KEY"\n'
    )
    configure(chosen, "openai-compatible", "no-vision-model", more=MAY_READ + second)
    session = boot()
    session.chat("hello")  # too short to be read for facts
    _finish_jobs()

    _use_tool(session, "view_image", path=str(image))
    session.shutdown()

    assert _spent_today() == pytest.approx(PRICE_OF_A_CALL)


def test_a_turn_that_fails_counts_at_once(
    decoy: ModelServer, chosen: ModelServer, boot: Boot
) -> None:
    """BB-600: today's sum got the calls before the error only when the session ended."""
    configure(chosen, *PRICED)
    chosen.calls = [{"name": "get_current_datetime", "input": {}}]
    chosen.during_answer = lambda: chosen.missing_models.add("gpt-4o")
    session = boot()

    with pytest.raises(httpx.HTTPStatusError):
        session.chat("What time is it?")

    assert _spent_today() == pytest.approx(PRICE_OF_A_CALL)
    session.shutdown()
    assert _spent_today() == pytest.approx(PRICE_OF_A_CALL)
