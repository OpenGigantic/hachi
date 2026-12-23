"""How Hachi estimates what a model call used that ended before the provider said so."""

from __future__ import annotations

from dataclasses import replace
from typing import Any

import pytest

from hachi.core.agent._unfinished_calls import FinishedCall, best_estimate
from hachi.core.llm import Message, TokenUsage, UnfinishedCall

CUT = UnfinishedCall(model="m", written="x" * 250)  # 100 tokens at most
SYSTEM = "s" * 5_000  # 2,000 tokens at most


def _request(size: int, dynamic_system: str = "It's noon.") -> dict[str, Any]:
    """A request whose estimate is *size* tokens."""
    rest = size * 5 // 2 - len(SYSTEM) - len(dynamic_system)
    messages = [Message(role="user", content="m" * rest)]
    return {
        "messages": messages,
        "system_prompt": SYSTEM,
        "tools": [],
        "dynamic_system": dynamic_system,
    }


def _last(usage: TokenUsage, estimated_tokens: int = 10_000) -> FinishedCall:
    return FinishedCall(estimated_tokens, usage, asked_at=0.0, dynamic_system="It's noon.")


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
def test_a_prompt_that_no_cache_holds_has_the_full_price(
    last: FinishedCall, asked_at: float
) -> None:
    used = best_estimate(CUT, _request(11_000), last, asked_at)

    assert used == TokenUsage(input_tokens=6_600, output_tokens=60)


def test_a_history_that_got_shorter_is_new_to_the_cache() -> None:
    """After a compaction, the messages that the cache holds are gone from the request."""
    used = best_estimate(CUT, _request(5_000), CACHED, asked_at=1.0)

    assert used == TokenUsage(input_tokens=3_000, output_tokens=60)


def test_what_a_server_adds_to_each_prompt_is_not_multiplied() -> None:
    """A small prompt can count for much more than its text, such as with a chat template."""
    last = _last(TokenUsage(input_tokens=9_000), estimated_tokens=3_000)

    used = best_estimate(CUT, _request(4_000), last, asked_at=1.0)

    assert used == TokenUsage(input_tokens=10_000, output_tokens=100)


def test_on_claude_a_new_turn_finds_the_messages_up_to_the_last_question() -> None:
    """The time of a turn follows its question, so the cache holds only what comes before it."""
    usage = TokenUsage(input_tokens=10, cache_read_tokens=4_990, cache_creation_tokens=1_000)
    request = _request(11_000, "It's 1 pm.")
    text = request["messages"][0].content
    # The last question ends after 7,500 tokens, and its answer has 500.
    parts = [text[:17_500], "", text[17_500:18_750], text[18_750:20_000], text[20_000:]]
    request["messages"] = [
        Message(role=role, content=part)
        for role, part in zip(["user", "assistant"] * 2 + ["user"], parts, strict=True)
    ]

    same_turn = best_estimate(CUT, _request(11_000), _last(usage), asked_at=1.0)
    next_turn = best_estimate(CUT, request, _last(usage), asked_at=1.0)
    other_chat = best_estimate(CUT, _request(11_000, "It's 1 pm."), _last(usage), asked_at=1.0)

    assert (same_turn.cache_read_tokens, same_turn.cache_creation_tokens) == (6_000, 600)
    assert (next_turn.cache_read_tokens, next_turn.cache_creation_tokens) == (5_700, 900)
    assert (other_chat.cache_read_tokens, other_chat.cache_creation_tokens) == (1_200, 5_400)


def test_what_the_server_had_reported_counts_first() -> None:
    reported = TokenUsage(input_tokens=5, cache_read_tokens=7_995)
    call = replace(CUT, usage=reported)

    used = best_estimate(call, _request(10_000), CACHED, asked_at=1.0)
    counted = best_estimate(
        replace(call, usage=reported.model_copy(update={"output_tokens": 70})), _request(10_000)
    )

    assert used == reported.model_copy(update={"output_tokens": 80})
    assert counted.output_tokens == 70
