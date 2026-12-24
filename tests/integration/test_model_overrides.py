"""``[[routing.model_overrides]]`` tells Hachi about a model, or corrects what it knows."""

from __future__ import annotations

from collections.abc import Callable

import pytest

from hachi.core.config import load_effective_config
from hachi.core.llm import ModelRegistry
from hachi.gateway.orchestrator import AgentSession
from tests.integration.model_server import ModelServer, configure

_PRICE = "input_per_mtok = 100\noutput_per_mtok = 200\n"


def _override(model: str, more: str) -> str:
    return f'[[routing.model_overrides]]\nid = "{model}"\n{more}'


@pytest.mark.usefixtures("decoy")
def test_a_price_for_an_unknown_model_counts_toward_the_cap(
    chosen: ModelServer, boot: Callable[[], AgentSession]
) -> None:
    """BB-598: the setting had no effect, so the model cost nothing and no cap could stop it."""
    limits = "[limits]\nmax_session_cost_usd = 0.01\n"
    configure(chosen, "openai-compatible", "own-model", _override("own-model", _PRICE) + limits)
    session = boot()

    answer = session.chat("Hello.")

    assert "cost cap of $0.01" in answer
    assert chosen.requests == []


def test_an_entry_changes_only_what_it_names(chosen: ModelServer) -> None:
    configure(chosen, "anthropic", "claude-haiku-5-5")
    before = ModelRegistry.build(load_effective_config(), None).get("claude-haiku-5-5")
    configure(chosen, "anthropic", "claude-haiku-5-5", _override("claude-haiku-5-5", _PRICE))

    after = ModelRegistry.build(load_effective_config(), None).get("claude-haiku-5-5")

    assert before is not None
    assert after is not None
    assert after.pricing is not None
    assert (after.pricing.input_per_mtok, after.pricing.output_per_mtok) == (100, 200)
    assert after.model_copy(update={"pricing": before.pricing}) == before


def test_a_mistake_in_one_entry_is_named_and_the_others_count(
    chosen: ModelServer, caplog: pytest.LogCaptureFixture
) -> None:
    wrong = _override("wrong-model", 'input_per_mtok = "cheap"\noutput_per_mtok = 1\n')
    without_id = "[[routing.model_overrides]]\ncontext_window = 5\n"
    right = _override("own-model", _PRICE)
    configure(chosen, "openai-compatible", "own-model", wrong + without_id + right)

    registry = ModelRegistry.build(load_effective_config(), None)

    assert registry.get("wrong-model") is None
    assert registry.get("own-model") is not None
    assert "routing.model_overrides" in caplog.text
    assert "wrong-model" in caplog.text
    assert "needs an id" in caplog.text
