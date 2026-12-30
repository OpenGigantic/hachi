"""How Hachi estimates what a model call used that ended before the provider said so."""

from __future__ import annotations

from dataclasses import replace
from typing import Any

import pytest

from hachi.core.agent._prompt_cache import KnownCall, remember_call
from hachi.core.agent._unfinished_calls import best_estimate
from hachi.core.llm import Message, TokenUsage, UnfinishedCall

CUT = UnfinishedCall(model="m", written="x" * 250)  # 100 tokens at most
SYSTEM = "s" * 5_000  # 2,000 tokens at most


def _request(size: int, dynamic_system: str = "", first: str = "m") -> dict[str, Any]:
    """A request whose estimate is *size* tokens, in messages of 1,000 after the system prompt."""
    texts = [first * 2_500, *["m" * 2_500] * (size // 1_000 - 3)]
    texts[-1] = texts[-1][len(dynamic_system) :]
    messages = [Message(role="user", content=text) for text in texts]
    return {
        "messages": messages,
        "system_prompt": SYSTEM,
        "tools": [],
        "dynamic_system": dynamic_system,
    }


def _last(usage: TokenUsage, estimated_tokens: int = 10_000) -> KnownCall:
    return remember_call(_request(estimated_tokens), usage, asked_at=0.0)


# 10,000 estimated tokens were really 6,000, and the provider's cache held most of them.
CACHED = _last(TokenUsage(input_tokens=1_000, cache_read_tokens=5_000))


def test_without_another_call_it_is_the_most_that_the_call_can_use() -> None:
    assert best_estimate(CUT, _request(10_000)) == TokenUsage(
        input_tokens=10_000, output_tokens=100
    )


def test_the_last_call_tells_how_large_a_token_is_and_what_the_cache_holds() -> None:
    """BB-557: the prompt was counted at more tokens than it had, and all at the full price."""
    used = best_estimate(CUT, _request(11_000), CACHED, asked_at=299.0)

    assert used == TokenUsage(input_tokens=600, cache_read_tokens=6_000, output_tokens=60)


@pytest.mark.parametrize(
    ("last", "asked_at"),
    [
        pytest.param(CACHED, 300.0, id="the cache forgets a prompt after 5 minutes"),
        pytest.param(_last(TokenUsage(input_tokens=6_000)), 1.0, id="nothing was cached"),
    ],
)
def test_a_prompt_that_no_cache_holds_has_the_full_price(last: KnownCall, asked_at: float) -> None:
    used = best_estimate(CUT, _request(11_000), last, asked_at)

    assert used == TokenUsage(input_tokens=6_600, output_tokens=60)


def test_a_history_that_got_shorter_is_new_to_the_cache() -> None:
    """After a compaction, the messages that the cache holds are gone from the request."""
    used = best_estimate(CUT, _request(5_000, first="s"), CACHED, asked_at=1.0)

    assert used == TokenUsage(input_tokens=3_000, output_tokens=60)


def test_a_provider_that_used_its_cache_once_uses_it_again() -> None:
    """BB-594: after new tools, a call finds nothing in the cache, and the next one does."""
    missed = remember_call(_request(10_000), TokenUsage(input_tokens=6_000), 1.0, before=CACHED)

    used = best_estimate(CUT, _request(11_000), missed, asked_at=2.0)

    assert used == TokenUsage(input_tokens=600, cache_read_tokens=6_000, output_tokens=60)


def test_what_a_server_adds_to_each_prompt_is_not_multiplied() -> None:
    """A small prompt can count for much more than its text, such as with a chat template."""
    last = _last(TokenUsage(input_tokens=9_000), estimated_tokens=3_000)

    used = best_estimate(CUT, _request(4_000), last, asked_at=1.0)

    assert used == TokenUsage(input_tokens=10_000, output_tokens=100)


def _claude_request(roles: str, time: str) -> dict[str, Any]:
    """A request of 1,000 tokens for each letter of *roles* and for the text of the turn.

    The letters stand for a question, an answer, a tool call, and its result.
    """
    text = "m" * 2_500
    blocks = {
        "c": [{"type": "tool_use", "id": "t1", "name": "look", "input": {"at": text}}],
        "r": [{"type": "tool_result", "tool_use_id": "t1", "content": text}],
    }
    messages = [
        Message(role="user" if role in "qr" else "assistant", content=blocks.get(role, text))
        for role in roles
    ]
    turn = time * (2_500 // len(time))
    return {"messages": messages, "system_prompt": SYSTEM, "tools": [], "dynamic_system": turn}


@pytest.mark.parametrize(
    ("last", "cached"), [("qaqaqaq", 9_000), ("qaqcrcr", 5_000)], ids=["chat", "after tools"]
)
def test_on_claude_a_new_turn_finds_the_prompt_up_to_the_last_question(
    last: str, cached: int
) -> None:
    """The text of a turn follows its question, and the next turn has another one (BB-567)."""
    usage = TokenUsage(input_tokens=10, cache_read_tokens=4_990, cache_creation_tokens=5_000)
    known = remember_call(_claude_request(last, "It's noon. "), usage, asked_at=0.0)

    same_turn = best_estimate(CUT, _claude_request(last, "It's noon. "), known, asked_at=1.0)
    request = _claude_request(f"{last}aq", "It's 1 pm. ")
    next_turn = best_estimate(CUT, request, known, asked_at=1.0)

    assert same_turn.cache_read_tokens == 10_000
    assert next_turn.cache_read_tokens == pytest.approx(cached, rel=0.05)
    assert next_turn.cache_creation_tokens == pytest.approx(12_000 - cached, rel=0.05)


def test_what_the_server_had_reported_counts_first() -> None:
    reported = TokenUsage(input_tokens=5, cache_read_tokens=7_995)
    call = replace(CUT, usage=reported)

    used = best_estimate(call, _request(10_000), CACHED, asked_at=1.0)
    counted = best_estimate(
        replace(call, usage=reported.model_copy(update={"output_tokens": 70})), _request(10_000)
    )

    assert used == reported.model_copy(update={"output_tokens": 80})
    assert counted.output_tokens == 70
