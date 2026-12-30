"""Why a model's answer ended, from the reasons that Claude and OpenAI-style servers give."""

from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from hachi.core.llm._client import LLMResponse

_DECLINED = frozenset({"refusal", "content_filter"})
_OUT_OF_TOKENS = frozenset({"max_tokens", "length"})
_WINDOW_FULL = "model_context_window_exceeded"
# A limit ended the answer, also in the middle of a tool call.
OUT_OF_ROOM = _OUT_OF_TOKENS | {_WINDOW_FULL}
_OUT_OF_RESOURCES = "insufficient_system_resource"


def was_declined(response: LLMResponse) -> bool:
    """Return whether the model declined to answer. Any text before that isn't an answer."""
    return response.stop_reason in _DECLINED


def reached_token_limit(response: LLMResponse) -> bool:
    """Return whether the output-token limit ended the answer. Thinking counts toward it."""
    return response.stop_reason in _OUT_OF_TOKENS


def filled_window(response: LLMResponse) -> bool:
    """Return whether the conversation and the answer filled the model's context window."""
    return response.stop_reason == _WINDOW_FULL


def lacked_resources(response: LLMResponse) -> bool:
    """Return whether the server gave up, as DeepSeek says it."""
    return response.stop_reason == _OUT_OF_RESOURCES


def is_whole(response: LLMResponse) -> bool:
    """Return whether the model wrote its answer to the end."""
    ends = (was_declined, reached_token_limit, filled_window, lacked_resources)
    return not response.interruption and not any(ended(response) for ended in ends)
