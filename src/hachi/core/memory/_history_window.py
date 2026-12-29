"""How much of a conversation the model is sent, and what stays when it grows too long."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from hachi.core.errors import ConfigError

if TYPE_CHECKING:
    from collections.abc import Sequence

    from hachi.core.llm import Message

# About right for English. A character of most other scripts takes 2 to 4 bytes and about as
# many times more tokens than a Latin letter.
_BYTES_PER_TOKEN = 4
_IMAGE_BYTES = 1_600 * _BYTES_PER_TOKEN  # A picture is priced by its size, not by its encoding.
_FEWEST_KEPT = 2  # A tool call and its result.
_OPENING = 2  # The first question and its answer often say what the conversation is about.


# Without a known context window, such as for a local model.
DEFAULT_BUDGET = 24_000
# Room for about 30 full tool results. The whole prompt then stays under 100,000 tokens, where
# some models cost more.
_LARGEST_BUDGET = 60_000


def parse_active_token_budget(value: str) -> int:
    """Return the token budget in an environment value, or raise a clear error.

    Args:
        value: The raw value of ``HACHI_MAX_ACTIVE_TOKENS``.

    Returns:
        A positive whole number of tokens.

    Raises:
        ConfigError: The value is not a positive whole number of tokens.
    """
    text = value.strip()
    if not text.isascii() or not text.isdigit() or int(text) <= 0:
        raise ConfigError(
            "HACHI_MAX_ACTIVE_TOKENS must be a positive whole number of tokens; "
            f"got {value!r}. Set it to a whole number such as 24000, or remove it.",
            http_status=400,
        )
    return int(text)


def choose_budget(context_window: int | None) -> int:
    """Return the most tokens that the history may take.

    Args:
        context_window: The most tokens that the model accepts, or None when that isn't known.
            The other half is for the instructions, the tools, and the answer.
    """
    if context_window is None:
        return DEFAULT_BUDGET
    return min(context_window // 2, _LARGEST_BUDGET)


def count_tokens(messages: Sequence[Message]) -> int:
    """Estimate the tokens that *messages* take."""
    return sum(_count_bytes(message.content) for message in messages) // _BYTES_PER_TOKEN


def _count_bytes(content: str | list[dict[str, Any]]) -> int:
    if isinstance(content, str):
        return len(content.encode("utf-8", "surrogatepass"))
    return sum(_count_block_bytes(block) for block in content)


def _count_block_bytes(block: dict[str, Any]) -> int:
    if block.get("type") in {"image", "image_url"}:
        return _IMAGE_BYTES
    nested = block.get("content")
    if isinstance(nested, list):  # a tool result that holds blocks of its own
        return _count_bytes(nested)
    return _count_bytes(str(block))


def count_opening(history: Sequence[Message], max_tokens: int) -> int:
    """Return how many messages at the start of a conversation always stay.

    Args:
        history: The conversation.
        max_tokens: The most tokens that the history may take.
    """
    opening = history[:_OPENING]
    if len(opening) == _OPENING and _calls_a_tool(opening[-1]):
        opening = opening[:-1]  # Its result comes later and may be dropped.
    return len(opening) if count_tokens(opening) <= max_tokens // 8 else 0


def _calls_a_tool(message: Message) -> bool:
    return isinstance(message.content, list) and any(
        block.get("type") == "tool_use" for block in message.content
    )


def count_recent(history: Sequence[Message], max_messages: int, max_tokens: int) -> int:
    """Return how many of the newest messages stay when a conversation is shortened.

    They take at most half of each limit, so the next message doesn't cross it again.

    Args:
        history: The conversation.
        max_messages: The most messages that the history may have.
        max_tokens: The most tokens that it may take.
    """
    most = max(_FEWEST_KEPT, max_messages // 2, min(4, max_messages - 2))
    kept = 0
    room = max_tokens // 2 * _BYTES_PER_TOKEN
    for message in reversed(history[-most:]):
        room -= _count_bytes(message.content)
        if room < 0 and kept >= _FEWEST_KEPT:
            break
        kept += 1
    return kept
