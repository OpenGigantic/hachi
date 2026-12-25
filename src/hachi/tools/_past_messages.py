"""Write past messages for the model, those that can hold text from outside labeled as data."""

from __future__ import annotations

from typing import TYPE_CHECKING

from hachi.core.memory import is_own_text
from hachi.core.security import guard_untrusted
from hachi.core.sessions import ATTACHED_FILE
from hachi.core.storage import find_excerpt

if TYPE_CHECKING:
    from collections.abc import Callable, Iterable

    from hachi.core.sessions import Turn


def write_messages(
    turns: Iterable[Turn], query: str, size: int, introduce: Callable[[Turn], str]
) -> str:
    """Write one line for each message.

    Args:
        turns: The messages.
        query: What the reader looks for. A long message shows the part that has the most of it.
        size: The most characters to show of each message.
        introduce: Returns what the line says before the text.

    Returns:
        The lines. Those that can repeat a file, a web page, or another person come last,
        labeled as data.
    """
    own: list[str] = []
    outside: list[str] = []
    for turn in turns:
        is_own = is_own_text(turn) and ATTACHED_FILE not in turn.text
        text = " ".join(find_excerpt(turn.text, query, size).split())
        (own if is_own else outside).append(f"- {introduce(turn)}: {text}")
    if outside:
        labeled, _ = guard_untrusted(
            "\n".join(outside),
            "past messages that can repeat a file, a web page, or another person",
        )
        own.append(labeled)
    return "\n".join(own)
