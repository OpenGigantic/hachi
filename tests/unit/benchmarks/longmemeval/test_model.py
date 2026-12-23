"""Tests for the cached model client."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from benchmarks.longmemeval.model import CachedClient, ModelCallError, ReplyCache, price
from hachi.core.llm import BaseLLMClient, LLMResponse, Message, TokenUsage

_HELLO = [Message(role="user", content="hello")]


class _CountingClient(BaseLLMClient):
    """A model that numbers its answers, or fails."""

    model = "fake"

    def __init__(self, error: Exception | None = None) -> None:
        self.calls = 0
        self._error = error

    def generate(
        self,
        messages: list[Message],
        system_prompt: str | None = None,
        tools: list[dict[str, Any]] | None = None,
        dynamic_system: str | None = None,
    ) -> LLMResponse:
        if self._error is not None:
            raise self._error
        self.calls += 1
        usage = TokenUsage(input_tokens=10, output_tokens=2, cache_read_tokens=90)
        return LLMResponse(content=f"answer {self.calls}", stop_reason="end_turn", usage=usage)


def test_the_same_request_reaches_the_model_once_even_after_a_restart(tmp_path: Path) -> None:
    model = _CountingClient()
    cache = ReplyCache(tmp_path / "replies.db")
    first = CachedClient(cache, lambda: model).generate(_HELLO)
    cache.close()

    reopened = ReplyCache(tmp_path / "replies.db")
    second = CachedClient(reopened, None).generate(_HELLO)

    assert first.content == second.content == "answer 1"
    assert model.calls == 1
    assert cache.spend.calls == 1
    assert cache.spend.input_tokens == 100
    assert reopened.spend.calls == 0


def test_cached_tokens_are_priced_apart_from_the_rest() -> None:
    million = 1_000_000

    assert price(TokenUsage(input_tokens=million)) == pytest.approx(0.10)
    assert price(TokenUsage(cache_creation_tokens=million)) == pytest.approx(0.125)
    assert price(TokenUsage(cache_read_tokens=million)) == pytest.approx(0.01)
    assert price(TokenUsage(output_tokens=million)) == pytest.approx(0.50)


def test_any_change_to_the_request_asks_again(tmp_path: Path) -> None:
    model = _CountingClient()
    cache = ReplyCache(tmp_path / "replies.db")
    client = CachedClient(cache, lambda: model)

    client.generate(_HELLO)
    client.generate(_HELLO, "system")
    client.generate(_HELLO, None, None, "dynamic")
    CachedClient(cache, lambda: model, repeat=1).generate(_HELLO)

    assert model.calls == 4


def test_offline_refuses_a_request_it_has_not_seen(tmp_path: Path) -> None:
    client = CachedClient(ReplyCache(tmp_path / "replies.db"), None)

    with pytest.raises(ModelCallError, match="isn't cached"):
        client.generate(_HELLO)


def test_a_prompt_over_the_price_limit_is_refused(tmp_path: Path) -> None:
    model = _CountingClient()
    client = CachedClient(ReplyCache(tmp_path / "replies.db"), lambda: model)

    with pytest.raises(ModelCallError, match="price limit"):
        client.generate([Message(role="user", content="x" * 400_000)])
    assert model.calls == 0


def test_a_failed_call_is_remembered_and_not_cached(tmp_path: Path) -> None:
    cache = ReplyCache(tmp_path / "replies.db")
    client = CachedClient(cache, lambda: _CountingClient(TimeoutError("slow")))

    with pytest.raises(TimeoutError):
        client.generate(_HELLO)

    assert [str(error) for error in client.errors] == ["slow"]
    assert CachedClient(cache, _CountingClient).generate(_HELLO).content == "answer 1"
