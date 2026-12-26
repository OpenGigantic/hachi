"""What a spending cap allows when another model stands in for the first one."""

from __future__ import annotations

from collections.abc import Callable

import pytest

from hachi.core.agent import (
    ExecutionLoop,
    SpendCapReachedError,
    SubAgentMemory,
    ToolRegistry,
    cap_title_client,
)
from hachi.core.events import BUDGET_UNENFORCED
from hachi.core.llm import CostTracker, Message, OpenAICompatibleClient
from hachi.core.resilience import HealthRecorder, ResilientClient, RetryPolicy
from hachi.gateway.orchestrator import AgentSession
from tests.integration.model_server import ModelServer, configure

LOCAL, PAID = "own-model", "gpt-4o"
ONCE = RetryPolicy(max_attempts=1, breaker_threshold=1)
QUESTION = [Message(role="user", content="Hello")]


def _client(address: str, model: str) -> OpenAICompatibleClient:
    return OpenAICompatibleClient(f"{address}/v1", model, api_key="k")


@pytest.mark.usefixtures("decoy")
@pytest.mark.parametrize("period", ["daily", "session", "turn"])
def test_a_paid_fallback_stays_under_the_cap(
    chosen: ModelServer,
    start_server: Callable[[], ModelServer],
    boot: Callable[[], AgentSession],
    period: str,
) -> None:
    """The first model has no price, so nothing limited what the second one cost."""
    paid = start_server()
    chosen.missing_models = {LOCAL}
    configure(
        chosen,
        "openai-compatible",
        LOCAL,
        f'[limits]\nmax_{period}_cost_usd = 0.01\n[routing]\ndefault_model = "{LOCAL}"\n'
        f'[routing.capabilities]\nreasoning = ["{LOCAL}", "{PAID}"]\n'
        f'[providers.paid]\nkind = "openrouter"\nmodel = "{PAID}"\n'
        f'base_url = "{paid.url}/v1"\napi_key_env = "CHOSEN_KEY"\n',
    )

    answer = boot().chat("Which roles exist?")

    assert answer.startswith(f"[BUDGET LIMIT REACHED] {period} cost cap of $0.01")
    assert LOCAL in chosen.models
    assert paid.requests == []


def test_a_call_that_starts_at_a_paid_fallback_stays_under_the_cap(
    chosen: ModelServer, start_server: Callable[[], ModelServer]
) -> None:
    """While the first model is known to be down, the fallback gets the first request."""
    paid = start_server()
    is_down = HealthRecorder("local", ONCE)
    is_down.record_failure()
    fallback = (_client(paid.url, PAID), HealthRecorder("paid", ONCE))
    client = ResilientClient(_client(chosen.url, LOCAL), ONCE, is_down, [fallback])
    capped = cap_title_client(client, CostTracker(), (0, 0.01))

    with pytest.raises(SpendCapReachedError, match="session cost cap"):
        capped.generate(QUESTION)

    assert paid.requests == []


@pytest.mark.usefixtures("decoy")
def test_a_fallback_without_a_price_is_named(chosen: ModelServer) -> None:
    """A cost cap can't stop such a model, and only the first one was looked at."""
    chosen.missing_models = {LOCAL}
    fallback = (_client("https://models.example", "mystery"), HealthRecorder("cloud", ONCE))
    client = ResilientClient(
        _client(chosen.url, LOCAL), ONCE, HealthRecorder("local", ONCE), [fallback]
    )
    events: list[tuple[str, dict[str, object]]] = []
    loop = ExecutionLoop(
        client,
        ToolRegistry(),
        SubAgentMemory(),
        cost_tracker=CostTracker(),
        max_cost_usd=1.0,
        on_event=lambda name, data=None: events.append((name, data or {})),
    )
    loop.add_user_message("Hello")

    with pytest.raises(Exception, match="502"):
        loop.run()
    loop.shutdown()

    [warning] = [data["message"] for name, data in events if name == BUDGET_UNENFORCED]
    assert "no price for mystery" in str(warning)
