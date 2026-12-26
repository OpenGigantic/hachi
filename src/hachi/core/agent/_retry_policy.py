"""Unified LLM retry delay, context-overflow recovery, and orphan-turn cleanup (BB-373)."""

from __future__ import annotations

import json
import logging
import random
import time
from typing import TYPE_CHECKING, Any

from hachi.core.resilience import extract_retry_after_seconds

if TYPE_CHECKING:
    from collections.abc import Callable

    from hachi.core.llm import LLMResponse

logger = logging.getLogger(__name__)

_OVERFLOW_HINTS: tuple[str, ...] = (
    "context_length_exceeded",
    "maximum context length",
    "prompt is too long",
    "input is too long",
    "too many tokens",
    "exceeds the maximum number of tokens",
    "token count exceeds",
    "request too large",
)


def is_context_overflow_error(exc: BaseException) -> bool:
    """Return True when *exc* is a provider context-length / prompt-too-long error."""
    status = getattr(exc, "status_code", None)
    if status is None:
        resp = getattr(exc, "response", None)
        status = getattr(resp, "status_code", None)
    if isinstance(status, int) and status not in (400, 413):
        return False
    message = str(exc).lower()
    return any(hint in message for hint in _OVERFLOW_HINTS)


def max_stream_attempts(client: object, default_attempts: int) -> int:
    """Return 1 when *client* already enforces its own stream retries, else *default_attempts*."""
    return 1 if getattr(client, "_handles_stream_retries", False) else default_attempts


def compute_retry_delay(exc: BaseException, *, base_delay: float, attempt: int) -> float:
    """Compute retry sleep honoring HTTP ``Retry-After`` or jittered exponential backoff."""
    retry_after = extract_retry_after_seconds(exc)
    if retry_after is not None:
        return retry_after
    backoff = base_delay * (2 ** max(0, attempt - 1))
    return backoff * random.uniform(0.5, 1.5) if backoff > 0.0 else 0.0  # noqa: S311 - retry jitter


def sleep_before_retry(
    exc: Exception,
    *,
    attempt: int,
    max_attempts: int,
    base_delay: float,
) -> None:
    """Log and sleep for the computed retry delay."""
    wait_s = compute_retry_delay(exc, base_delay=base_delay, attempt=attempt)
    logger.warning(
        "LLM stream failed pre-output (attempt %d/%d): %s; retrying in %.1fs",
        attempt,
        max_attempts,
        exc,
        wait_s,
    )
    time.sleep(wait_s)


def _estimate_prompt_overhead(
    system_prompt: str | None,
    dynamic_system: str | None,
    tools: list[dict[str, Any]] | None,
) -> tuple[int, int]:
    """Estimate (system_tokens, tool_tokens) without importing memory internals."""
    system_chars = len(system_prompt or "") + len(dynamic_system or "")
    tool_chars = len(json.dumps(tools, default=str)) if tools else 0
    return system_chars // 4, tool_chars // 4


def sync_memory_context_budget(
    memory: object,
    client: object,
    gen_kwargs: dict[str, Any],
) -> None:
    """Update *memory*'s derived token budget for *client*'s model and current prompt overhead."""
    configure = getattr(memory, "configure_for_model", None)
    if not callable(configure):
        return
    model = getattr(client, "model", None)
    if not isinstance(model, str) or not model:
        return
    sys_tokens, tool_tokens = _estimate_prompt_overhead(
        gen_kwargs.get("system_prompt"),
        gen_kwargs.get("dynamic_system"),
        gen_kwargs.get("tools"),
    )
    configure(model, system_tokens=sys_tokens, tool_tokens=tool_tokens)


def generate_with_overflow_recovery(
    generate_fn: Callable[[dict[str, Any]], LLMResponse],
    *,
    memory: object,
    client: object,
    gen_kwargs: dict[str, Any],
    on_event: Callable[[str, dict[str, Any]], None],
) -> LLMResponse:
    """Sync context budget, call *generate_fn*, and compact+retry once on HTTP 400 overflow."""
    sync_memory_context_budget(memory, client, gen_kwargs)
    try:
        return generate_fn(gen_kwargs)
    except Exception as exc:
        if not is_context_overflow_error(exc):
            raise
        force_compact = getattr(memory, "force_compact_for_overflow", None)
        if not callable(force_compact) or not force_compact():
            raise
        logger.warning("Recovered from context overflow via emergency compaction; retrying turn")
        on_event("compaction", {"reason": "context_overflow"})
        retry_kwargs = dict(gen_kwargs)
        retry_kwargs["messages"] = getattr(memory, "history", gen_kwargs.get("messages", []))
        return generate_fn(retry_kwargs)


def _is_plain_user_prompt(msg: object) -> bool:
    """Return True only for a plain text user prompt, never a tool_result block list."""
    return getattr(msg, "role", None) == "user" and isinstance(getattr(msg, "content", None), str)


def rollback_orphan_user_turn(memory: object, *, partial_text: str) -> bool:
    """Remove an unpaired trailing plain user prompt when a turn aborts with no output."""
    if partial_text:
        return False
    history = getattr(memory, "history", None)
    if not isinstance(history, list) or not history:
        return False
    if not _is_plain_user_prompt(history[-1]):
        return False
    lock = getattr(memory, "_history_lock", None)
    if lock is not None:
        with lock:
            if history and _is_plain_user_prompt(history[-1]):
                history.pop()
                return True
        return False
    history.pop()
    return True
