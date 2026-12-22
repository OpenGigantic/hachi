"""Keeps the part of a reply that arrived before the connection to the model broke."""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING

import anthropic
import httpx

from hachi.core.llm._client import LLMResponse
from hachi.core.llm._provider_reply import ProviderReplyError

if TYPE_CHECKING:
    from collections.abc import Callable

logger = logging.getLogger(__name__)

_BREAKS = (httpx.HTTPError, httpx.StreamError, anthropic.AnthropicError, ProviderReplyError)


def keep_what_arrived(
    ask: Callable[..., LLMResponse], on_delta: Callable[[str], None], **request: object
) -> LLMResponse:
    """Return the model's reply, or the text that arrived before it broke off.

    A reply that broke off says why in ``interruption``. It has no tool calls, because
    one could be incomplete.

    Args:
        ask: Sends the request, and calls ``on_delta`` with each piece of text.
        on_delta: Receives each piece of text.
        **request: The other arguments for *ask*.

    Raises:
        Exception: Whatever *ask* raises before any text has arrived.
    """
    arrived: list[str] = []

    def _keep(piece: str) -> None:
        arrived.append(piece)
        on_delta(piece)

    try:
        return ask(on_delta=_keep, **request)
    except _BREAKS as exc:
        text = "".join(arrived).strip()
        if not text:
            raise
        logger.warning("The reply broke off after %d characters", len(text), exc_info=True)
        return LLMResponse(content=text, interruption=_reason(exc))


def _reason(exc: Exception) -> str:
    """Say in one sentence why the reply broke off."""
    if isinstance(exc, ProviderReplyError):
        return exc.detail.rstrip(".") + "."
    if isinstance(exc, anthropic.APIStatusError):
        return f"The model's server reported an error: {exc.message.rstrip('.')}."
    return "The connection to the model's server broke."
