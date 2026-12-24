"""Count the model calls that a provider bills although no whole reply came of them.

A Stop, the time limit, or a broken connection can end a call before the provider says what
it used. A call that was tried again, or that a fallback model answered in the end, can
leave such calls behind too (BB-556).
"""

from __future__ import annotations

import math
import time
from contextlib import contextmanager
from functools import partial
from typing import TYPE_CHECKING, Any

from hachi.core.agent._prompt_cache import KnownCall, density_of, remember_call
from hachi.core.agent._spend_guard import estimate_usage
from hachi.core.llm import (
    TokenUsage,
    UnfinishedCall,
    keep_what_arrived,
    log_requests,
    prompt_tokens,
    unfinished_calls,
)

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator, Mapping

    from hachi.core.llm import CostTracker, LLMResponse, LoggedRequest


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

    It keeps the last call to each model whose usage the provider reported, because the next
    one repeats its prompt.
    """

    def __init__(self, get_tracker: Callable[[], CostTracker | None]) -> None:
        """Start without any call.

        Args:
            get_tracker: Returns what counts the loop's spending, if anything does.
        """
        self._get_tracker = get_tracker
        self._known: dict[str, KnownCall] = {}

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
            used = best_estimate(call, request, self._known.get(call.model), asked_at)
            if call.usage is not None:
                self._remember(call.model, request, call.usage, asked_at)
            return used

        with count_unfinished_calls(record, _estimate) as requests:
            response = keep_what_arrived(send, on_delta, **request)
        if response is None:
            return response  # A client can fail without an error, and the loop says so.
        if response.interruption:
            logged = unfinished_calls(requests[-1:])
            # A client that doesn't use Hachi's HTTP client leaves no request in the log.
            call = logged[0] if logged else UnfinishedCall(model="", written=response.content)
            return response.model_copy(update={"usage": _estimate(call)})
        if requests:
            self._remember(requests[-1].model, request, response.usage, asked_at)
        return response

    def _remember(
        self, model: str, request: Mapping[str, Any], usage: TokenUsage, asked_at: float
    ) -> None:
        """Keep what the provider reported about a call, unless it reported nothing."""
        if prompt_tokens(usage):
            before = self._known.get(model)
            self._known[model] = remember_call(request, usage, asked_at, before)


def best_estimate(
    call: UnfinishedCall,
    request: Mapping[str, Any],
    last: KnownCall | None = None,
    asked_at: float = 0.0,
) -> TokenUsage:
    """Return what an unfinished call most likely used.

    A cap needs an estimate that errs high, and a record doesn't. So this prefers what the
    server had said, then what it said about the last call, over a count of bytes.

    Args:
        call: The unfinished call.
        request: The keyword arguments for the client.
        last: The last call of the same conversation to the same model whose usage is known.
        asked_at: When the call began, on the monotonic clock.
    """
    most = estimate_usage(request, call.written)
    if call.usage is not None:
        density = density_of(call.usage, most.input_tokens)
        output = call.usage.output_tokens or math.ceil(most.output_tokens * density)
        return call.usage.model_copy(update={"output_tokens": output})
    if last is None:
        return most
    output = math.ceil(most.output_tokens * last.density)
    return last.expect(request, asked_at).model_copy(update={"output_tokens": output})
