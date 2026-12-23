"""Shorten the answers of sub-agents so that the reader can see that something is missing."""

from __future__ import annotations

import json
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Sequence

# How much of a sub-agent's answer its report shows, which is about 1,000 words. The report
# around it still fits into TOOL_RESULT_CHARS.
REPORT_ANSWER_CHARS = 6_000

# Room for the note that shorten() adds.
_NOTE_ROOM = 150


def shorten(text: str, limit: int) -> str:
    """Return the first *limit* characters of *text*, and a note about the rest if there is any."""
    missing = len(text) - limit
    if missing <= 0:
        return text
    return (
        f"{text[:limit]}\n[Cut here: {missing:,} of {len(text):,} characters are missing. "
        "Delegate a narrower task to get them.]"
    )


def fit_in_json(texts: Sequence[str], room: int) -> list[str]:
    """Shorten the longest of *texts* until all of them fit into one JSON document.

    Args:
        texts: The texts, which stay in this order.
        room: How many characters they may take together, escaped as JSON writes them.
    """
    fitted = list(texts)
    shortest_first = sorted(range(len(texts)), key=lambda index: _json_length(texts[index]))
    for place, index in enumerate(shortest_first):
        share = room // (len(texts) - place)
        if _json_length(texts[index]) > share:
            keep = max(0, share - _NOTE_ROOM)
            escapes = _json_length(texts[index][:keep]) - keep
            fitted[index] = shorten(texts[index], max(0, keep - escapes))
        room -= _json_length(fitted[index])
    return fitted


def _json_length(text: str) -> int:
    """Return how many characters *text* takes between the quotes of a JSON string."""
    return len(json.dumps(text, ensure_ascii=False)) - 2
