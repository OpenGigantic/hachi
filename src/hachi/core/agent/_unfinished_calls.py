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
    ModelCallStoppedError,
    TokenUsage,
    UnfinishedCall,
    keep_what_arrived,
    log_requests,
    prompt_tokens,
    unfinished_calls,
)

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator, Mapping

    from hachi.core.agent._spend_guard import Refusal
    from hachi.core.llm import CostTracker, LLMResponse, LoggedRequest


class TryRefusedError(ModelCallStoppedError):
    """A cap has no room for a request of a model call, so neither it nor another one goes out."""


@contextmanager
def count_unfinished_calls(
    record: Callable[[str, TokenUsage], object] | None,
    estimate: Callable[[UnfinishedCall], TokenUsage],
    refuse: Callable[[LoggedRequest], str | None],
) -> Iterator[list[LoggedRequest]]:
    """Record each billed request of this block, except the one that its reply came from.

    Args:
        record: Takes the model and what it used. Without it, nothing is recorded.
        estimate: Returns what an unfinished call used.
        refuse: Returns why a request may not be sent, or None. It is asked before each one,
            when the ones before it are recorded.

    Yields:
        The requests that the block sends. When it ends without an error, its reply came
        from the last one.

    Raises:
        TryRefusedError: *refuse* gave a reason.
    """
    seen = 0

    def _record_up_to(end: int) -> None:
        nonlocal seen
        ended, seen = requests[seen:end], end
        if record is not None:
            for call in unfinished_calls(ended):
                record(call.model, estimate(call))

    def _before_each(request: LoggedRequest) -> None:
        _record_up_to(len(requests))
        if reason := refuse(request):
            raise TryRefusedError(reason)

    has_reply = False
    with log_requests(_before_each) as requests:
        try:
            yield requests
            has_reply = True
        finally:
            _record_up_to(len(requests) - has_reply)


def _chat_feature() -> str:
    """Return the default usage feature label for chat calls."""
    return "chat"


class ChatCalls:
    """Asks the model for one execution loop, and counts the calls without a whole reply.

    It keeps the last call to each model whose usage the provider reported, because the next
    one repeats its prompt.
    """

    def __init__(
        self,
        get_tracker: Callable[[], CostTracker | None],
        refuse: Callable[[dict[str, Any], LoggedRequest], Refusal | None],
        get_feature: Callable[[], str] = _chat_feature,
    ) -> None:
        """Start without any call.

        Args:
            get_tracker: Returns what counts the loop's spending, if anything does.
            refuse: Returns the cap that a request doesn't fit under, if any. It takes the
                arguments of the call and the request that is about to go out for it.
            get_feature: Returns the usage feature label for calls this loop makes.
        """
        self._refusal: Refusal | None = None
        self._get_tracker = get_tracker
        self._refuse = refuse
        self._get_feature = get_feature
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
            Exception: Whatever *send* raises before any text has arrived. When a cap has
                no room for the next request, ``take_refusal`` returns it.
        """
        self._refusal = None
        asked_at = time.monotonic()
        tracker = self._get_tracker()
        record = None if tracker is None else partial(tracker.record, feature=self._get_feature())

        def _estimate(call: UnfinishedCall) -> TokenUsage:
            used = best_estimate(call, request, self._known.get(call.model), asked_at)
            if call.usage is not None:
                self._remember(call.model, request, call.usage, asked_at)
            return used

        def _refuse_request(asked: LoggedRequest) -> str | None:
            self._refusal = self._refuse(request, asked)
            return self._refusal.reason if self._refusal else None

        with count_unfinished_calls(record, _estimate, _refuse_request) as requests:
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

    def take_refusal(self) -> Refusal | None:
        """Return the cap that kept a request of the last call from going out, once."""
        refusal, self._refusal = self._refusal, None
        return refusal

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
