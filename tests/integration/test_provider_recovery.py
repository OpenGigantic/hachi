"""A provider that failed for a while is asked again when its cooldown is over."""

from __future__ import annotations

import time
from collections.abc import Callable
from typing import Any

import pytest

from hachi.core import resilience
from hachi.gateway.orchestrator import AgentSession
from tests.integration.model_server import ModelServer, configure

COOLDOWN = 30.0


class _Clock:
    """Stands in for the ``time`` module in ``hachi.core.resilience``, with a settable now."""

    def __init__(self) -> None:
        self.now = 1000.0

    def monotonic(self) -> float:
        return self.now

    def __getattr__(self, name: str) -> Any:
        return getattr(time, name)


@pytest.fixture
def clock(monkeypatch: pytest.MonkeyPatch) -> _Clock:
    fake = _Clock()
    monkeypatch.setattr(resilience, "time", fake)
    return fake


@pytest.mark.usefixtures("decoy")
def test_a_provider_that_is_back_is_used_again_in_the_same_session(
    chosen: ModelServer,
    start_server: Callable[[], ModelServer],
    boot: Callable[[], AgentSession],
    clock: _Clock,
) -> None:
    """BB-593: the chat stayed with the fallback until its session ended."""
    fallback = start_server()
    configure(
        chosen,
        "openai-compatible",
        "first",
        more='[routing.capabilities]\nreasoning = ["first", "second"]\n'
        f"[routing.resilience]\nbreaker_threshold = 2\nbreaker_cooldown_s = {COOLDOWN}\n"
        f'[providers.fallback]\nkind = "groq"\nmodel = "second"\nbase_url = "{fallback.url}/v1"\n',
    )
    session = boot()

    def _asked() -> list[str]:
        """Send a message, and return the names of the providers that it reached."""
        chosen.requests.clear()
        fallback.requests.clear()
        session.chat("Hello")
        first = (
            "first" if any(r["model"] == "first" and r["stream"] for r in chosen.requests) else ""
        )
        second = "second" if any(r["model"] == "second" for r in fallback.requests) else ""
        return [name for name in (first, second) if name]

    chosen.missing_models = {"first"}
    assert [_asked(), _asked()] == [["first", "second"]] * 2
    assert _asked() == ["second"]  # Two failures opened the breaker.

    clock.now += COOLDOWN
    assert _asked() == ["first", "second"]  # One try, which fails.
    assert _asked() == ["second"]

    clock.now += COOLDOWN
    chosen.missing_models = set()
    assert _asked() == ["first"]
    assert _asked() == ["first"]
