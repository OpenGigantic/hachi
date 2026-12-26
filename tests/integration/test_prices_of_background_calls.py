"""Calls outside a turn cost what the user's own prices say (BB-671)."""

from __future__ import annotations

import json
from collections.abc import Callable

import pytest

from hachi.cli.commands._session_titles import retitle_sessions
from hachi.core.config import get_hachi_paths
from hachi.core.llm import Capability, Message, load_background_client, today_utc_str
from hachi.core.runtime.job_handlers import handle_extract_fact
from hachi.core.sessions import SessionStore
from hachi.gateway.orchestrator import AgentSession
from tests.integration.model_server import EXCHANGE, ModelServer, configure

pytestmark = pytest.mark.usefixtures("decoy")

RATES = {"input_per_mtok": 100, "output_per_mtok": 200}
PRICE_OF_A_CALL = 0.3  # 1,000 tokens each way at RATES
CAP = "[limits]\nmax_daily_cost_usd = 0.5\n"


def _in_the_settings(server: ModelServer, more: str) -> None:
    price = "".join(f"{key} = {value}\n" for key, value in RATES.items())
    override = f'[[routing.model_overrides]]\nid = "own-model"\n{price}'
    configure(server, "openai-compatible", "own-model", override + more)


def _in_the_registry(server: ModelServer, more: str) -> None:
    configure(server, "openai-compatible", "own-model", more)
    entry = {"id": "own-model", "provider": "own", "capabilities": ["REASONING"], **RATES}
    (get_hachi_paths().config_dir / "model-registry.json").write_text(json.dumps([entry]))


@pytest.fixture(params=[_in_the_settings, _in_the_registry], ids=["settings", "registry"])
def give_price(request: pytest.FixtureRequest) -> Callable[[ModelServer, str], None]:
    """Return a function that gives the model its price in one of the two places."""
    place: Callable[[ModelServer, str], None] = request.param
    return place


def _spent_today() -> float:
    store = SessionStore()
    try:
        return store.get_daily_spend(today_utc_str())
    finally:
        store.shutdown()


def test_facts_count_at_the_price_that_the_user_gave(
    chosen: ModelServer, give_price: Callable[[ModelServer, str], None]
) -> None:
    give_price(chosen, "")

    assert handle_extract_fact(session_id="s1", text=EXCHANGE) == "extracted_typed:1"

    assert _spent_today() == pytest.approx(PRICE_OF_A_CALL)


def test_a_cap_refuses_facts_at_the_price_that_the_user_gave(
    chosen: ModelServer, give_price: Callable[[ModelServer, str], None]
) -> None:
    give_price(chosen, CAP)

    assert handle_extract_fact(session_id="s1", text=EXCHANGE) == "skipped:spend_cap"

    assert chosen.requests == []


def test_new_titles_for_saved_sessions_stop_at_the_cap(
    chosen: ModelServer, give_price: Callable[[ModelServer, str], None]
) -> None:
    give_price(chosen, CAP)
    store = SessionStore()
    session_id = store.start_session(model="own-model")
    store.log_message(session_id, "user", "Plan my trip to Lisbon.")
    client = load_background_client(Capability.TITLE_GENERATION)

    report = retitle_sessions(store, [session_id], client, force=True)
    store.shutdown()

    assert chosen.requests == []
    assert "daily cost cap of $0.50" in report.refused[0]["reason"]


def test_a_summary_counts_at_the_price_that_the_user_gave(
    chosen: ModelServer,
    boot: Callable[[], AgentSession],
    give_price: Callable[[ModelServer, str], None],
) -> None:
    give_price(chosen, "")
    session = boot()

    for n in range(240):
        session.memory.add_message(Message(role=("user", "assistant")[n % 2], content=f"m{n}"))
    session.memory.prepare_for_turn()

    chosen.wait_for("Summarize this dropped")
    session.shutdown()
    assert _spent_today() == pytest.approx(len(chosen.requests) * PRICE_OF_A_CALL)
