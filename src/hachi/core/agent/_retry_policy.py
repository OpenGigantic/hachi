"""Detect provider context overflows and recover with one compacted retry (BB-1456)."""

from __future__ import annotations

import json
import logging
from collections.abc import Mapping
from contextlib import suppress
from typing import TYPE_CHECKING, Any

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
    "reduce the length of the messages",
)


def _status_of(exc: BaseException) -> int | None:
    """Return the HTTP status carried directly or on *exc*'s response, if any."""
    response = getattr(exc, "response", None)
    for status in (
        getattr(exc, "status_code", None),
        getattr(exc, "status", None),
        getattr(response, "status_code", None),
    ):
        if isinstance(status, int) and not isinstance(status, bool):
            return status
    return None


def _texts_in(value: object) -> list[str]:
    """Return the string values nested in *value*, oldest or first field first."""
    if isinstance(value, str):
        return [value]
    if isinstance(value, bytes):
        return [value.decode("utf-8", "replace")]
    if isinstance(value, Mapping):
        return [text for item in value.values() for text in _texts_in(item)]
    if isinstance(value, list | tuple):
        return [text for item in value for text in _texts_in(item)]
    return []


def _decode_text(text: str) -> list[str]:
    """Return strings in *text*, parsed as JSON when it holds an error object."""
    stripped = text.strip()
    if not stripped:
        return []
    try:
        parsed = json.loads(stripped)
    except ValueError:
        return [stripped]
    return _texts_in(parsed)


def _response_texts(response: object) -> list[str]:
    """Return the body text of *response*, when it exposes one."""
    for attribute in ("text", "content", "body"):
        raw: object = None
        with suppress(Exception):
            raw = getattr(response, attribute)
        if raw is None:
            continue
        if isinstance(raw, bytes):
            raw = raw.decode("utf-8", "replace")
        if isinstance(raw, str) and raw.strip():
            return _decode_text(raw)
        if isinstance(raw, Mapping):
            return _texts_in(raw)
    return []


def _exception_texts(exc: BaseException) -> list[str]:
    """Return text from *exc*, its structured body, and its response body."""
    texts = [str(exc)]
    body = getattr(exc, "body", None)
    if isinstance(body, Mapping):
        texts.extend(_texts_in(body))
    elif isinstance(body, str):
        texts.extend(_decode_text(body))
    elif isinstance(body, bytes):
        texts.extend(_decode_text(body.decode("utf-8", "replace")))
    response = getattr(exc, "response", None)
    if response is not None:
        texts.extend(_response_texts(response))
    return [text for text in texts if text]


def is_context_overflow_error(exc: BaseException) -> bool:
    """Return True when *exc* is a provider context-length or prompt-too-long error.

    Reads the exception text, a structured error body, and the response body that
    OpenAI-compatible servers send with the reason.

    Args:
        exc: The exception raised by a model call.

    Returns:
        True when the exception reports that the prompt is over the context window.
    """
    status = _status_of(exc)
    if status is not None and status not in (400, 413):
        return False
    text = " ".join(_exception_texts(exc)).lower()
    return any(hint in text for hint in _OVERFLOW_HINTS)


def generate_with_overflow_recovery(
    generate: Callable[[dict[str, Any]], LLMResponse],
    *,
    memory: object,
    gen_kwargs: dict[str, Any],
    on_event: Callable[[str, dict[str, Any]], None],
) -> LLMResponse:
    """Call *generate*, compact once on a context overflow, and retry once.

    Args:
        generate: Sends one request built from the keyword arguments it receives.
        memory: Conversation memory that may shorten itself for overflow recovery.
        gen_kwargs: The keyword arguments for the first model call.
        on_event: Receives ``compaction`` with the overflow reason after shortening.

    Returns:
        The model reply from the first call or from the single retry.

    Raises:
        Exception: The original error when it isn't a context overflow, when memory
            cannot shorten itself, or the error of the retried call.
    """
    try:
        return generate(gen_kwargs)
    except Exception as exc:
        if not is_context_overflow_error(exc):
            raise
        compact = getattr(memory, "force_compact_for_overflow", None)
        if not callable(compact) or not compact():
            raise
        logger.warning("Recovered from context overflow via emergency compaction; retrying")
        on_event("compaction", {"reason": "context_overflow"})
        retry_kwargs = dict(gen_kwargs)
        retry_kwargs["messages"] = list(getattr(memory, "history", gen_kwargs.get("messages", [])))
        return generate(retry_kwargs)
