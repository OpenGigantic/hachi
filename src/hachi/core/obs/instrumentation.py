"""Observability helpers that emit OTel spans, GenAI SemConv attributes, and metrics.

All helpers degrade to cheap no-ops when tracing and metrics are disabled, so
the default runtime keeps zero OTel overhead.
"""

from __future__ import annotations

import contextlib
import time
from typing import TYPE_CHECKING, Any

from hachi.core.obs import metrics, tracing
from hachi.core.obs.spans import (
    ATTR_GEN_AI_AGENT_NAME,
    ATTR_GEN_AI_OPERATION_NAME,
    ATTR_GEN_AI_REQUEST_MODEL,
    ATTR_GEN_AI_RESPONSE_MODEL,
    ATTR_GEN_AI_SYSTEM,
    ATTR_GEN_AI_TOOL_NAME,
    ATTR_GEN_AI_USAGE_CACHE_CREATION_TOKENS,
    ATTR_GEN_AI_USAGE_CACHE_READ_TOKENS,
    ATTR_GEN_AI_USAGE_INPUT_TOKENS,
    ATTR_GEN_AI_USAGE_OUTPUT_TOKENS,
    SPAN_LLM_GENERATE,
    SPAN_MEMORY_RECALL,
    SPAN_PERMISSION_CHECK,
    SPAN_SUBAGENT,
    SPAN_TOOL_CALL,
)

if TYPE_CHECKING:
    from collections.abc import Iterator

_QUEUE_GAUGE_NAME = "hachi.jobs.queue_depth"
_QUEUE_DEPTH_LIMIT = 1000
_registered_queue_ids: set[int] = set()


_STATUS_KINDS: dict[int, str] = {
    401: "auth",
    403: "auth",
    429: "rate_limit",
    529: "overloaded",
}

_NAME_KINDS: tuple[tuple[tuple[str, ...], str], ...] = (
    (("timeout",), "timeout"),
    (("ratelimit",), "rate_limit"),
    (("connection", "network"), "connection"),
    (("cancel",), "cancelled"),
)


def _classify_status_code(status: int) -> str:
    """Map an HTTP status code to a bounded provider-error metric label."""
    if status in _STATUS_KINDS:
        return _STATUS_KINDS[status]
    if status >= 500:
        return "server_error"
    return "client_error" if status >= 400 else "unknown"


def classify_provider_error(exc: BaseException) -> str:
    """Classify an LLM provider exception into a bounded metric label.

    Args:
        exc: Exception raised during an LLM generation call.

    Returns:
        Short error category such as ``"rate_limit"``, ``"timeout"``, or ``"server_error"``.
    """
    status = getattr(exc, "status_code", None)
    if isinstance(status, int):
        return _classify_status_code(status)
    if isinstance(exc, TimeoutError):
        return "timeout"
    name = type(exc).__name__.lower()
    for needles, label in _NAME_KINDS:
        if any(needle in name for needle in needles):
            return label
    return "unknown"


@contextlib.contextmanager
def observed_llm_call(model: str, *, provider: str = "") -> Iterator[None]:
    """Open an ``llm.generate`` span with GenAI SemConv attributes and record latency/errors.

    The span covers one outer generation call. Latency includes any retries and
    waits inside that call, and an error is counted only when the call ends in one.

    Args:
        model: Requested model identifier.
        provider: Optional provider name (for example ``"anthropic"`` or ``"google"``).

    Yields:
        Control to the LLM invocation block.
    """
    attrs: dict[str, Any] = {
        "model": model,
        ATTR_GEN_AI_OPERATION_NAME: "chat",
        ATTR_GEN_AI_REQUEST_MODEL: model,
    }
    if provider:
        attrs["provider"] = provider
        attrs[ATTR_GEN_AI_SYSTEM] = provider

    start = time.monotonic()
    with tracing.span(SPAN_LLM_GENERATE, **attrs):
        try:
            yield
        except Exception as exc:
            kind = classify_provider_error(exc)
            if kind != "cancelled":
                metrics.record_provider_error(model, kind)
            raise
        finally:
            metrics.record_llm_call(model, latency_ms=(time.monotonic() - start) * 1000.0)


def stamp_llm_usage(
    model: str,
    usage: object,
    *,
    request_model: str = "",
) -> None:
    """Stamp token counts and GenAI SemConv response attributes onto the active span.

    Keeps the legacy ``llm_*`` attributes alongside OTel GenAI Semantic Convention
    keys so existing dashboards and tests remain compatible.

    Args:
        model: Model identifier returned by the provider (or the requested model).
        usage: Token usage object with ``input_tokens``, ``output_tokens``,
            ``cache_read_tokens``, and ``cache_creation_tokens`` attributes.
        request_model: Optional requested model identifier for ``llm_model``.
    """
    if usage is None:
        return
    input_tokens = int(getattr(usage, "input_tokens", 0) or 0)
    output_tokens = int(getattr(usage, "output_tokens", 0) or 0)
    cache_read = int(getattr(usage, "cache_read_tokens", 0) or 0)
    cache_creation = int(getattr(usage, "cache_creation_tokens", 0) or 0)
    resolved_model = model or request_model or "unknown"
    tracing.add_span_attributes(
        llm_input_tokens=input_tokens,
        llm_output_tokens=output_tokens,
        llm_cache_read_tokens=cache_read,
        llm_cache_creation_tokens=cache_creation,
        llm_model=request_model or resolved_model,
        **{
            ATTR_GEN_AI_RESPONSE_MODEL: resolved_model,
            ATTR_GEN_AI_USAGE_INPUT_TOKENS: input_tokens,
            ATTR_GEN_AI_USAGE_OUTPUT_TOKENS: output_tokens,
            ATTR_GEN_AI_USAGE_CACHE_READ_TOKENS: cache_read,
            ATTR_GEN_AI_USAGE_CACHE_CREATION_TOKENS: cache_creation,
            "hachi.tokens.input": input_tokens,
            "hachi.tokens.output": output_tokens,
            "hachi.tokens.cache_read": cache_read,
            "hachi.tokens.cache_creation": cache_creation,
        },
    )


def record_usage_metrics(
    model: str,
    usage: object,
    *,
    provider: str = "",
    feature: str = "unattributed",
    cost_usd: float = 0.0,
) -> None:
    """Record token, cache, and cost metrics for one LLM call.

    Args:
        model: Model identifier used for the call.
        usage: Token usage object (or ``None`` when unavailable).
        provider: Provider label (defaults to ``"unknown"`` when empty).
        feature: Usage feature label (for example ``"chat"``, ``"subagent"``, ``"titling"``).
        cost_usd: Estimated USD cost for the call.
    """
    model_id = model or "unknown"
    provider_label = provider or "unknown"
    feature_label = feature or "unattributed"
    if usage is not None:
        input_tokens = int(getattr(usage, "input_tokens", 0) or 0)
        output_tokens = int(getattr(usage, "output_tokens", 0) or 0)
        cache_read = int(getattr(usage, "cache_read_tokens", 0) or 0)
        cache_creation = int(getattr(usage, "cache_creation_tokens", 0) or 0)
        metrics.record_tokens(model_id, "input", input_tokens)
        metrics.record_tokens(model_id, "output", output_tokens)
        metrics.record_tokens(model_id, "cache_read", cache_read)
        metrics.record_tokens(model_id, "cache_creation", cache_creation)
        metrics.record_cache_call()
        if cache_read > 0:
            metrics.record_cache_hit()
    if cost_usd > 0:
        metrics.record_cost(model_id, provider_label, feature_label, cost_usd)


@contextlib.contextmanager
def observed_tool_call(tool_name: str) -> Iterator[None]:
    """Open a ``tool.call`` span and record tool call count and latency metrics.

    Args:
        tool_name: Registered tool name being executed.

    Yields:
        Control to the tool execution block.
    """
    start = time.monotonic()
    errored = False
    with tracing.span(
        SPAN_TOOL_CALL,
        tool=tool_name,
        **{
            ATTR_GEN_AI_OPERATION_NAME: "execute_tool",
            ATTR_GEN_AI_TOOL_NAME: tool_name,
        },
    ):
        try:
            yield
        except Exception as exc:
            if type(exc).__name__ != "SuspendWorkflow":
                errored = True
            raise
        finally:
            metrics.record_tool_call(
                tool_name,
                error=errored,
                latency_ms=(time.monotonic() - start) * 1000.0,
            )


@contextlib.contextmanager
def observed_permission_check(tool_name: str) -> Iterator[None]:
    """Open a ``permission.check`` span around the tool access refusal check.

    Args:
        tool_name: Name of the tool being checked.

    Yields:
        Control to the permission check block.
    """
    with tracing.span(SPAN_PERMISSION_CHECK, tool_name=tool_name):
        yield


@contextlib.contextmanager
def observed_subagent(role: str, *, model: str = "") -> Iterator[None]:
    """Open an ``agent.delegate`` span for a delegated sub-agent execution.

    Args:
        role: Role name of the delegated sub-agent.
        model: Optional model identifier used by the sub-agent.

    Yields:
        Control to the sub-agent execution block.
    """
    attrs: dict[str, Any] = {
        "role": role,
        ATTR_GEN_AI_OPERATION_NAME: "invoke_agent",
        ATTR_GEN_AI_AGENT_NAME: role,
    }
    if model:
        attrs["model"] = model
        attrs[ATTR_GEN_AI_REQUEST_MODEL] = model
    with tracing.span(SPAN_SUBAGENT, **attrs):
        yield


@contextlib.contextmanager
def observed_memory_recall(*, backend: str = "") -> Iterator[None]:
    """Open a ``memory.recall`` span and record memory recall latency.

    Args:
        backend: Optional memory backend name (for example ``"fts5"`` or ``"sqlite"``).

    Yields:
        Control to the memory recall block.
    """
    attrs: dict[str, Any] = {"kind": backend} if backend else {}
    start = time.monotonic()
    with tracing.span(SPAN_MEMORY_RECALL, **attrs):
        try:
            yield
        finally:
            metrics.record_memory_recall(latency_ms=(time.monotonic() - start) * 1000.0)


def register_queue_depth_gauge(job_queue: object, *, enabled: bool = True) -> None:
    """Register the ``hachi.jobs.queue_depth`` observable gauge for *job_queue*.

    Uses duck-typing so ``core/obs`` never imports ``hachi.jobs``. Safe to call
    repeatedly for the same queue instance; duplicate registrations are skipped.

    Args:
        job_queue: Live job queue implementing ``pending_count()`` or ``get_pending()``.
        enabled: Skip registration when ``False`` (for example metrics disabled).
    """
    if not enabled or job_queue is None:
        return
    qid = id(job_queue)
    if qid in _registered_queue_ids:
        return

    def _read_depth() -> int:
        count_fn = getattr(job_queue, "pending_count", None)
        if callable(count_fn):
            return int(count_fn())
        get_pending = getattr(job_queue, "get_pending", None)
        if callable(get_pending):
            return len(get_pending(limit=_QUEUE_DEPTH_LIMIT))
        return 0

    metrics.register_gauge_source(_QUEUE_GAUGE_NAME, _read_depth)
    _registered_queue_ids.add(qid)


def _reset_for_tests() -> None:
    """Clear registered queue ids (tests only)."""
    _registered_queue_ids.clear()
