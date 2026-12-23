"""Count the model calls that a provider bills although no whole reply came of them.

A Stop, the time limit, or a broken connection can end a call before the provider says what
it used. A call that was tried again, or that a fallback model answered in the end, can
leave such calls behind too (BB-556).
"""

from __future__ import annotations

import math
import time
from contextlib import contextmanager
from dataclasses import dataclass
from functools import partial
from typing import TYPE_CHECKING, Any

from hachi.core.agent._spend_guard import estimate_input_tokens, estimate_usage
from hachi.core.llm import (
    TokenUsage,
    UnfinishedCall,
    keep_what_arrived,
    log_requests,
    messages_in_cache,
    prompt_tokens,
    unfinished_calls,
)

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator, Mapping

    from hachi.core.llm import CostTracker, LLMResponse, LoggedRequest

# How long a provider's cache keeps a prompt that nobody sends again: Anthropic's default,
# and the least that OpenAI promises.
_CACHE_SECONDS = 300.0


@dataclass(frozen=True, slots=True)
class FinishedCall:
    """What the last finished call to a model tells about the next one.

    Attributes:
        estimated_tokens: Hachi's estimate of its prompt, from the number of bytes.
        usage: What the provider said that it used.
        asked_at: When it began, on the monotonic clock.
        dynamic_system: The part of its system prompt that changes with each turn.
    """

    estimated_tokens: int
    usage: TokenUsage
    asked_at: float
    dynamic_system: str = ""

    @property
    def density(self) -> float:
        """How many real tokens one estimated token is, and at most one."""
        return _density(self.usage, self.estimated_tokens)


@contextmanager
def count_unfinished_calls(
    record: Callable[[str, TokenUsage], object] | None,
    estimate: Callable[[UnfinishedCall], TokenUsage],
) -> Iterator[list[LoggedRequest]]:
    """Record each billed request of this block, except the one that its reply came from.

    Args:
        record: Takes the model and what it used. Without it, nothing is recorded.
        estimate: Returns what an unfinished call used.

    Yields:
        The requests that the block sends. When it ends without an error, its reply came
        from the last one.
    """
    has_reply = False
    with log_requests() as requests:
        try:
            yield requests
            has_reply = True
        finally:
            if record is not None:
                for call in unfinished_calls(requests[:-1] if has_reply else requests):
                    record(call.model, estimate(call))


class ChatCalls:
    """Asks the model for one execution loop, and counts the calls without a whole reply.

    It keeps the last finished call to each model, because the next one repeats its prompt.
    """

    def __init__(self, get_tracker: Callable[[], CostTracker | None]) -> None:
        """Start without any call.

        Args:
            get_tracker: Returns what counts the loop's spending, if anything does.
        """
        self._get_tracker = get_tracker
        self._finished: dict[str, FinishedCall] = {}

    def ask(
        self, send: Callable[..., LLMResponse], on_delta: Callable[[str], None], **request: Any
    ) -> LLMResponse:
        """Return the model's reply, or the text that arrived before it broke off.

        The caller counts the reply. A broken one has an estimate as its usage.

        Args:
            send: Sends the request, and calls ``on_delta`` with each piece of text.
            on_delta: Receives each piece of text.
            **request: The other arguments for *send*.

        Raises:
            Exception: Whatever *send* raises before any text has arrived.
        """
        asked_at = time.monotonic()
        tracker = self._get_tracker()
        record = None if tracker is None else partial(tracker.record, feature="chat")

        def _estimate(call: UnfinishedCall) -> TokenUsage:
            return best_estimate(call, request, self._finished.get(call.model), asked_at)

        with count_unfinished_calls(record, _estimate) as requests:
            response = keep_what_arrived(send, on_delta, **request)
        if response is None:
            return response  # A client can fail without an error, and the loop says so.
        if response.interruption:
            logged = unfinished_calls(requests[-1:])
            # A client that doesn't use Hachi's HTTP client leaves no request in the log.
            call = logged[0] if logged else UnfinishedCall(model="", written=response.content)
            return response.model_copy(update={"usage": _estimate(call)})
        if requests and prompt_tokens(response.usage):
            self._finished[requests[-1].model] = FinishedCall(
                estimate_input_tokens(**request),
                response.usage,
                asked_at,
                request.get("dynamic_system", ""),
            )
        return response


def best_estimate(
    call: UnfinishedCall,
    request: Mapping[str, Any],
    last: FinishedCall | None = None,
    asked_at: float = 0.0,
) -> TokenUsage:
    """Return what an unfinished call most likely used.

    A cap needs an estimate that errs high, and a record doesn't. So this prefers what the
    server had said, then what it said about the last finished call, over a count of bytes.

    Args:
        call: The unfinished call.
        request: The keyword arguments for the client.
        last: The last finished call of the same conversation to the same model.
        asked_at: When the call began, on the monotonic clock.
    """
    most = estimate_usage(request, call.written)
    if call.usage is not None:
        density = _density(call.usage, most.input_tokens)
        output = call.usage.output_tokens or math.ceil(most.output_tokens * density)
        return call.usage.model_copy(update={"output_tokens": output})
    if last is None:
        return most
    growth = most.input_tokens - last.estimated_tokens
    prompt = prompt_tokens(last.usage) + round(growth * last.density)
    is_recent = growth >= 0 and asked_at - last.asked_at < _CACHE_SECONDS
    cached = _cached_tokens(last, request) if is_recent else 0
    writes = last.usage.cache_creation_tokens > 0
    return TokenUsage(
        input_tokens=0 if writes else prompt - cached,
        cache_creation_tokens=prompt - cached if writes else 0,
        cache_read_tokens=cached,
        output_tokens=math.ceil(most.output_tokens * last.density),
    )


def _cached_tokens(last: FinishedCall, request: Mapping[str, Any]) -> int:
    """Return how much of the prompt the last call has left in the provider's cache."""
    if not last.usage.cache_read_tokens and not last.usage.cache_creation_tokens:
        return 0
    seen = prompt_tokens(last.usage)
    is_new_turn = request.get("dynamic_system", "") != last.dynamic_system
    if is_new_turn and last.usage.cache_creation_tokens:
        # Only Anthropic reports what it writes to its cache. It gets the time of the turn
        # after the question, so a new turn finds only what goes up to the last question.
        earlier = messages_in_cache(request["messages"])
        stable = estimate_input_tokens(earlier, request["system_prompt"], request["tools"])
        return min(seen, round(stable * last.density))
    return seen


def _density(usage: TokenUsage, estimated_tokens: int) -> float:
    return min(1.0, prompt_tokens(usage) / max(1, estimated_tokens))
