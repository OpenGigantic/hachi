"""Resilience layer: retry, circuit-breaker, and health tracking.

Closes debt D6 (600s Anthropic default; no retry/breaker). Design doc 13 §5.

``ResilientClient`` decorates any ``BaseLLMClient`` with:
  - a limit on the wait for a server to start answering (default 60s)
  - bounded exponential-backoff retry for transient errors (429, 5xx, timeout)
  - circuit-breaker with half-open hysteresis so a flapping provider can't
    oscillate the model mid-task (amendment A12)
  - latency and error-rate recording into ``ProviderHealth``

``resilient_call`` is a generic variant for ``SpeechProvider`` / ``SearchProvider``.
"""

from __future__ import annotations

import logging
import math
import random
import threading
import time
from collections import deque
from collections.abc import Callable, Generator
from dataclasses import dataclass
from typing import Any, Literal, TypeVar

from pydantic import BaseModel, ConfigDict

from hachi.core.llm import (
    BaseLLMClient,
    LLMResponse,
    Message,
    ModelCallStoppedError,
    ModelRequest,
    PictureRefusedError,
    close_llm_client,
    is_limited_for_a_time,
    leave_waits_to_caller,
    limit_first_answer,
    pause,
    pictures_are_required,
    read_wait,
    require_pictures,
    waits_belong_to_caller,
    worth_waiting_for,
)

logger = logging.getLogger(__name__)

T = TypeVar("T")

# HTTP status codes / exception patterns that indicate a transient error worth retrying.
_TRANSIENT_STATUS_CODES: frozenset[int] = frozenset({429, 500, 502, 503, 504, 529})

# Exception type names that are transient (matched by class name substring).
_TRANSIENT_EXCEPTION_NAMES: tuple[str, ...] = (
    "timeout",
    "Timeout",
    "RateLimitError",
    "APIConnectionError",
    "ConnectError",
    "ReadTimeout",
    "WriteTimeout",
    "PoolTimeout",
    "RemoteProtocolError",
    "InternalServerError",
    "OverloadedError",
    "ServiceUnavailable",
)


def _is_transient(exc: BaseException) -> bool:
    """Return ``True`` when *exc* is likely a transient error worth retrying."""
    # BB-120: an exception may explicitly opt in/out of retry (e.g. a request that
    # reached the server but was unanswered must not be re-sent).
    flag = getattr(exc, "transient", None)
    if isinstance(flag, bool):
        return flag
    cls_name = type(exc).__name__
    for name in _TRANSIENT_EXCEPTION_NAMES:
        if name in cls_name:
            return True
    # httpx / anthropic SDK may embed the status code as an attribute.
    status = getattr(exc, "status_code", None) or getattr(exc, "status", None)
    if isinstance(status, int) and status in _TRANSIENT_STATUS_CODES:
        return True
    return False


# ---------------------------------------------------------------------------
# RetryPolicy
# ---------------------------------------------------------------------------


class RetryPolicy(BaseModel):
    """Configures retry and circuit-breaker behavior.

    Args:
        max_attempts: Total number of attempts (1 = no retry).
        backoff_base_s: Base wait in seconds before the first retry; doubles each attempt.
        timeout_s: How long to wait for a model's server to start answering, in seconds.
            Default 60s.
        breaker_threshold: Consecutive failures before the breaker opens.
        breaker_cooldown_s: Seconds the breaker stays open before entering half-open.
    """

    model_config = ConfigDict(extra="ignore")

    max_attempts: int = 3
    backoff_base_s: float = 0.5
    timeout_s: float = 60.0
    breaker_threshold: int = 5
    breaker_cooldown_s: float = 30.0

    @classmethod
    def from_config(cls, config: Any) -> RetryPolicy:
        """Extract ``[routing.resilience]`` from a :class:`~hachi.core.config.ResolvedConfig`.

        Falls back to defaults when the section is absent.
        """
        try:
            routing = getattr(config, "routing", None)
            if routing is not None:
                res = getattr(routing, "resilience", None)
                if res is not None:
                    if isinstance(res, RetryPolicy):
                        return res
                    return cls.model_validate(res if isinstance(res, dict) else res.model_dump())
        except Exception:
            pass
        return cls()


# ---------------------------------------------------------------------------
# ProviderHealth
# ---------------------------------------------------------------------------


@dataclass
class ProviderHealth:
    """Live health snapshot for one provider instance.

    Attributes:
        provider: Provider name / registry key.
        available: ``False`` when the provider is known-broken.
        recent_error_rate: Fraction of recent calls that failed (0.0–1.0).
        p50_latency_ms: Median latency of successful calls in milliseconds.
        consecutive_failures: Number of failures without a success in between.
        breaker: Breaker state when the snapshot was taken.
        retry_at: When an open breaker lets a call through again, on the monotonic clock.
    """

    provider: str
    available: bool = True
    recent_error_rate: float = 0.0
    p50_latency_ms: float = 0.0
    consecutive_failures: int = 0
    breaker: Literal["closed", "open", "half_open"] = "closed"
    retry_at: float = math.inf

    def is_usable(self) -> bool:
        """Return ``True`` when the provider may be tried.

        The router keeps a snapshot until the next call, and no call goes to a provider whose
        breaker is open. So the snapshot itself knows when the cooldown is over (BB-593).
        """
        is_open = self.breaker == "open" and time.monotonic() < self.retry_at
        return self.available and not is_open


# ---------------------------------------------------------------------------
# HealthRecorder
# ---------------------------------------------------------------------------


class HealthRecorder:
    """Thread-safe recorder that tracks latency and failures for one provider.

    Maintains a sliding window of recent call outcomes and derives the
    :class:`ProviderHealth` snapshot consumed by the router.
    """

    _WINDOW = 20  # calls retained for error-rate calculation

    def __init__(
        self,
        provider: str,
        policy: RetryPolicy,
        *,
        on_update: Callable[[ProviderHealth], None] | None = None,
    ) -> None:
        self._provider = provider
        self._policy = policy
        self._lock = threading.Lock()
        self._outcomes: list[bool] = []  # True = success
        self._latencies_ms: list[float] = []
        self._consecutive_failures = 0
        self._breaker: Literal["closed", "open", "half_open"] = "closed"
        self._breaker_opened_at: float = 0.0
        #: The last failure, if it was a limit that a wait ends. It stays while the breaker
        #: keeps the provider from being asked.
        self.limit: Exception | None = None
        # H7: optional sink invoked after every outcome so a caller (the model
        # router) can wire real call results into its own provider-health view
        # instead of that view staying permanently at its boot-time default.
        self._on_update = on_update

    def _notify(self) -> None:
        if self._on_update is not None:
            self._on_update(self.snapshot())

    def record_success(self, latency_ms: float) -> None:
        """Record a successful call."""
        with self._lock:
            self._outcomes.append(True)
            self._latencies_ms.append(latency_ms)
            if len(self._outcomes) > self._WINDOW:
                self._outcomes.pop(0)
            if len(self._latencies_ms) > self._WINDOW:
                self._latencies_ms.pop(0)
            self._consecutive_failures = 0
            self.limit = None
            # Close breaker on success (even from half-open).
            self._breaker = "closed"
        self._notify()

    def record_failure(self, error: Exception | None = None) -> None:
        """Record a failed call and potentially open the circuit breaker."""
        if isinstance(error, PictureRefusedError):
            return  # The provider works, and may answer any call without a picture.
        with self._lock:
            self.limit = error if error and is_limited_for_a_time(error) else None
            self._end_cooldown()
            self._outcomes.append(False)
            if len(self._outcomes) > self._WINDOW:
                self._outcomes.pop(0)
            self._consecutive_failures += 1
            if (
                self._consecutive_failures >= self._policy.breaker_threshold
                and self._breaker == "closed"
            ):
                self._breaker = "open"
                self._breaker_opened_at = time.monotonic()
                logger.warning(
                    "HealthRecorder[%s]: circuit breaker OPENED after %d consecutive failures",
                    self._provider,
                    self._consecutive_failures,
                )
            elif self._breaker == "half_open":
                # A failed probe during the half-open trial must reopen the
                # breaker immediately. Without the half_open->open transition, a
                # still-flapping provider stuck in half-open would let every probe
                # through instead of backing off again.
                self._breaker = "open"
                self._breaker_opened_at = time.monotonic()
                logger.warning(
                    "HealthRecorder[%s]: half-open probe failed; circuit breaker REOPENED",
                    self._provider,
                )
        self._notify()

    def snapshot(self) -> ProviderHealth:
        """Return the current health snapshot (thread-safe)."""
        with self._lock:
            self._end_cooldown()
            n = len(self._outcomes)
            error_rate = sum(1 for ok in self._outcomes if not ok) / n if n > 0 else 0.0
            lats = sorted(self._latencies_ms)
            # Nearest-rank percentile: rank = ceil(p * n), 1-indexed, clamped to
            # [0, n-1] after converting to a 0-index. `len(lats) // 2` is off by
            # one for even-length datasets (e.g. n=4 picks index 2 instead of 1).
            p50 = lats[max(0, math.ceil(0.5 * len(lats)) - 1)] if lats else 0.0

            return ProviderHealth(
                provider=self._provider,
                available=True,
                recent_error_rate=error_rate,
                p50_latency_ms=p50,
                consecutive_failures=self._consecutive_failures,
                breaker=self._breaker,
                retry_at=self._breaker_opened_at + self._policy.breaker_cooldown_s,
            )

    def _end_cooldown(self) -> None:
        """Let one call through again when the breaker has been open for its cooldown."""
        waited = time.monotonic() - self._breaker_opened_at
        if self._breaker == "open" and waited >= self._policy.breaker_cooldown_s:
            self._breaker = "half_open"
            logger.info("HealthRecorder[%s]: circuit breaker → HALF-OPEN", self._provider)


# ---------------------------------------------------------------------------
# Generic resilient_call
# ---------------------------------------------------------------------------


def _wait_before_retry(exc: Exception, policy: RetryPolicy, attempt: int) -> float:
    """Return the seconds to wait before retry, honoring Retry-After when present."""
    if not waits_belong_to_caller() and (asked := read_wait(exc)) is not None:
        if asked == math.inf:
            raise exc
        return asked
    base_wait = policy.backoff_base_s * (2 ** (attempt - 1))
    return base_wait * random.uniform(0.5, 1.5) if base_wait > 0.0 else 0.0  # noqa: S311 - retry jitter, not crypto


def resilient_call(
    fn: Callable[[], T],
    policy: RetryPolicy,
    recorder: HealthRecorder,
    *,
    on_failover: Callable[[int, BaseException], None] | None = None,
) -> T:
    """Call *fn* with retry and circuit-breaker semantics.

    Args:
        fn: The callable to execute (must be idempotent).
        policy: Retry/breaker configuration.
        recorder: Health recorder that tracks outcomes.
        on_failover: Optional callback invoked on each retry ``(attempt, exc)``.

    Returns:
        The return value of *fn*.

    Raises:
        The last exception when all attempts are exhausted.
    """
    last_exc: BaseException | None = None
    for attempt in range(1, policy.max_attempts + 1):
        health = recorder.snapshot()
        if not health.is_usable():
            if last_exc is not None:
                raise last_exc
            raise RuntimeError(f"Provider {recorder._provider} circuit breaker is open")

        t0 = time.monotonic()
        try:
            result = fn()
            latency_ms = (time.monotonic() - t0) * 1000
            recorder.record_success(latency_ms)
            return result
        except ModelCallStoppedError:
            raise  # A Stop says nothing about the provider's health.
        except Exception as exc:
            last_exc = exc
            recorder.record_failure(exc)
            if not _is_transient(exc) or attempt >= policy.max_attempts:
                raise
            wait = _wait_before_retry(exc, policy, attempt)
            logger.debug(
                "resilient_call: attempt %d/%d failed (%s); retrying in %.2fs",
                attempt,
                policy.max_attempts,
                type(exc).__name__,
                wait,
            )
            if on_failover is not None:
                on_failover(attempt, exc)
            pause(wait)

    if last_exc is not None:
        raise last_exc
    raise RuntimeError("resilient_call: no attempts made")  # pragma: no cover


# ---------------------------------------------------------------------------
# ResilientClient
# ---------------------------------------------------------------------------


class ResilientClient(BaseLLMClient):
    """Decorates any :class:`~hachi.core.llm.BaseLLMClient` with retry and circuit-breaker.

    ``ResilientClient`` IS a ``BaseLLMClient``, so it is a drop-in replacement
    everywhere a ``BaseLLMClient`` is expected (the loop is unchanged).

    Fallback chain: when *inner* fails terminally (after retries / breaker open),
    the first element of *fallbacks* is tried.  On that failing too, the next is
    tried, and so on.  Each transition emits a ``provider.failover`` log event.

    Args:
        inner: The primary client.
        policy: Retry/breaker configuration.
        recorder: Health recorder for the primary provider.
        fallbacks: Optional ordered list of ``(client, recorder)`` fallback pairs.
        on_close: Optional callback called with each client after it closes.
    """

    def __init__(
        self,
        inner: BaseLLMClient,
        policy: RetryPolicy,
        recorder: HealthRecorder,
        fallbacks: list[tuple[BaseLLMClient, HealthRecorder]] | None = None,
        on_close: Callable[[BaseLLMClient], None] | None = None,
    ) -> None:
        self._inner = inner
        self._policy = policy
        self._recorder = recorder
        self._fallbacks: list[tuple[BaseLLMClient, HealthRecorder]] = fallbacks or []
        self._on_close = on_close
        for client in (inner, *(fallback for fallback, _recorder in self._fallbacks)):
            limit_first_answer(client, policy.timeout_s)
        # Expose `model` attribute from inner for cost tracking / introspection.
        self.model: str = getattr(inner, "model", "unknown")
        self._active_client: BaseLLMClient = inner

    def _call_with_chain(
        self,
        fn_builder: Callable[[BaseLLMClient], Callable[[], LLMResponse]],
        *,
        include_primary: bool = True,
        earlier: Exception | None = None,
    ) -> LLMResponse:
        """Drive the fallback chain for a given operation.

        A model that refuses a picture answers without it only after all others had the
        chance to look at it, and never inside ``require_pictures`` (BB-808).

        Args:
            fn_builder: Given a client, returns the zero-arg callable to try.
            include_primary: When ``False``, skip ``self._inner`` and start the
                chain at the first fallback. A mid-stream primary failure in
                ``generate_stream`` must not re-invoke the same primary that just
                failed; that risks a double-print/double-bill of a stream that
                already emitted partial output before it broke.
            earlier: Why the primary failed, when it was tried before this call. After a
                refused picture, the others only look, because the primary goes on without it.

        Raises:
            Exception: If no client answers: *earlier*, if the primary refused a picture, or
                else the error of one that is limited for a time, or else the last one.
        """
        chain = [(self._inner, self._recorder)] + self._fallbacks
        if not include_primary:
            chain = chain[1:]
        errors: list[Exception] = [earlier] if earlier else []
        is_free = not pictures_are_required()
        refusal = earlier if is_free and isinstance(earlier, PictureRefusedError) else None
        may_be_blind = is_free and refusal is None
        waiting = deque((*model, True) for model in chain)

        while waiting:
            client, recorder, looks_first = waiting.popleft()
            name = getattr(client, "model", "unknown")
            if errors:
                logger.warning("ResilientClient: failing over to model=%s", name)
            try:
                with require_pictures(required=looks_first):
                    response = resilient_call(fn_builder(client), self._policy, recorder)
                response.model = str(getattr(client, "model", ""))
                self._note_answer_of(client)
                return response
            except ModelCallStoppedError:
                raise
            except PictureRefusedError as exc:
                errors.append(exc)
                if may_be_blind:
                    waiting.append((client, recorder, False))
            except Exception as exc:
                errors.append(recorder.limit or exc)
                logger.error("ResilientClient: model=%s failed: %s", name, exc)

        # Why a model refused the picture says the most, unless it was asked again without it.
        errors.sort(key=lambda exc: isinstance(exc, PictureRefusedError) and not may_be_blind)
        raise refusal or worth_waiting_for(errors)

    # ------------------------------------------------------------------
    # BaseLLMClient interface
    # ------------------------------------------------------------------

    def generate(
        self,
        messages: list[Message],
        system_prompt: str | None = None,
        tools: list[dict[str, Any]] | None = None,
        dynamic_system: str | None = None,
    ) -> LLMResponse:
        """Generate a response via the chain with retry and circuit-breaker."""
        request = ModelRequest(messages, system_prompt, tools, dynamic_system)
        return self._call_with_chain(request.ask)

    def _fallback_stream_generate(
        self, request: ModelRequest, earlier: Exception
    ) -> Generator[str, None, LLMResponse]:
        """Run non-streaming generate across fallbacks and yield its text once.

        The loop repeats this call, so no fallback waits by itself (BB-787).
        """
        with leave_waits_to_caller():
            response = self._call_with_chain(request.ask, include_primary=False, earlier=earlier)
        if response.content:
            yield response.content
        return response

    def generate_stream(
        self,
        messages: list[Message],
        system_prompt: str | None = None,
        tools: list[dict[str, Any]] | None = None,
        dynamic_system: str | None = None,
    ) -> Generator[str, None, LLMResponse]:
        """Stream text deltas via the primary client (fallback uses generate)."""
        request = ModelRequest(messages, system_prompt, tools, dynamic_system)
        if not self._recorder.snapshot().is_usable():
            return (yield from self._stream_past_breaker(request))
        others_look = not pictures_are_required() and self._fallbacks_take(messages)
        try:
            return (yield from self._stream(request, others_look=others_look))
        except PictureRefusedError:
            if not others_look:
                raise
        return (yield from self._stream(request, others_look=False))

    def _stream_past_breaker(self, request: ModelRequest) -> Generator[str, None, LLMResponse]:
        """Stream one answer while the breaker keeps the primary from being asked first."""
        limit = self._recorder.limit
        error = limit or RuntimeError(
            f"Provider {self._recorder._provider} circuit breaker is open"
        )
        if self._fallbacks:
            logger.warning(
                "ResilientClient.generate_stream: primary circuit breaker open; "
                "failing over to fallback chain"
            )
            try:
                return (yield from self._fallback_stream_generate(request, error))
            except ModelCallStoppedError:
                raise
            except Exception as exc:
                error = exc
        if limit is None:
            raise error
        return (yield from self._stream(request, others_look=False, others_error=error))

    def _stream(
        self,
        request: ModelRequest,
        *,
        others_look: bool,
        others_error: Exception | None = None,
    ) -> Generator[str, None, LLMResponse]:
        """Stream one answer, or raise the refusal of a picture that *others_look* at too.

        *others_error* says why the other clients didn't answer, if they were asked before.
        """
        # Streaming complicates the retry/fallback story; we use the primary directly
        # for streaming and fall back to generate() on failure.
        t0 = time.monotonic()
        # BB-118: track whether any text reached the caller; after that, failing
        # over would append the fallback's full answer to the partial output.
        emitted = False
        try:
            # Capture and RETURN the inner generator's value (the final LLMResponse).
            # Delegate by hand (instead of `yield from`) so we can see whether a chunk
            # was yielded, while still capturing StopIteration.value; dropping it makes
            # this generator return None, so callers that read the streamed
            # response (loop.run -> response.usage) crash on a successful stream.
            inner_gen = request.stream(self._inner)
            while True:
                try:
                    with require_pictures(required=others_look):
                        chunk = next(inner_gen)
                except StopIteration as stop:
                    response: LLMResponse = stop.value
                    break
                emitted = True
                try:
                    yield chunk
                except GeneratorExit:
                    # BB-118: the consumer abandoned the stream (e.g. a user Stop);
                    # close the provider stream now, as `yield from` used to.
                    inner_gen.close()
                    raise
            latency_ms = (time.monotonic() - t0) * 1000
            self._recorder.record_success(latency_ms)
            self._note_answer_of(self._inner)
            return response
        except ModelCallStoppedError:
            raise
        except Exception as exc:
            self._recorder.record_failure(exc)
            if emitted or not self._fallbacks:
                # BB-118: mid-stream failure; never retry/fail over (matches
                # ExecutionLoop._stream_generate).
                raise
            if others_error is not None:
                raise worth_waiting_for([others_error, exc]) from exc
            logger.warning(
                "ResilientClient.generate_stream: primary failed (%s); "
                "falling back to generate() via chain",
                type(exc).__name__,
            )
            return (yield from self._fallback_stream_generate(request, exc))

    def _note_answer_of(self, client: BaseLLMClient) -> None:
        self._active_client = client
        self.model = getattr(client, "model", self.model)

    def _fallbacks_take(self, messages: list[Message]) -> bool:
        """Return whether a fallback that can be asked may look at the pictures of a chat."""
        return any(
            recorder.snapshot().is_usable() and client.pictures.takes(messages)
            for client, recorder in self._fallbacks
        )

    def close(self) -> None:
        """Close the connections of each client in the chain that holds any."""
        for client in (self._inner, *(client for client, _recorder in self._fallbacks)):
            close_llm_client(client)
            if self._on_close is not None:
                self._on_close(client)

    def list_models(self) -> list[str]:
        """Delegate to the inner client (no retry needed for model listing)."""
        try:
            return list(self._inner.list_models())
        except Exception:
            return []

    @property
    def supports_vision(self) -> bool:
        """Return ``True`` when the active client's model has the VISION capability.

        Delegates to the active client's ``supports_vision`` property so callers
        need not unwrap the resilience layer and failover updates the answer.
        """
        return bool(getattr(self._active_client, "supports_vision", False))

    @property
    def max_tokens(self) -> int:
        """Return the most output tokens one call can use, on the primary or a fallback.

        It is 0 when no client in the chain says how many it may generate.
        """
        clients = [self._inner, *(client for client, _recorder in self._fallbacks)]
        return max(int(getattr(client, "max_tokens", 0) or 0) for client in clients)

    @property
    def base_url(self) -> str:
        """Return the primary client's server address, or an empty string if it has none."""
        return str(getattr(self._inner, "base_url", ""))

    @property
    def _health(self) -> ProviderHealth:
        """Current health snapshot (convenience attribute)."""
        return self._recorder.snapshot()
