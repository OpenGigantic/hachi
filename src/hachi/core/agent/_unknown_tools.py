"""Answer a call of a tool that doesn't exist."""

from __future__ import annotations

import re
from collections import Counter
from typing import TYPE_CHECKING

from hachi.core.storage import find_words, read_words

if TYPE_CHECKING:
    from collections.abc import Mapping

_MOST_NAMES = 5
_BETWEEN_WORDS = re.compile(r"_|(?<=[a-z])(?=[A-Z])")


def answer_unknown_tool(name: str, groups: Mapping[str, str]) -> str:
    """Tell a model that guessed the *name* of a tool which similar ones there are (BB-844).

    Args:
        name: What the model called.
        groups: The group of each tool, by its name. The model may not have seen the tools
            outside of the group ``core``.
    """
    words = read_words(_BETWEEN_WORDS.sub(" ", name))
    found = {tool: find_words(tool, words) for tool in groups}
    shared = Counter(word for held in found.values() for word in held)
    scores = {tool: sum(1 / shared[word] for word in held) for tool, held in found.items()}
    similar = sorted(filter(scores.get, scores), key=lambda tool: (-scores[tool], tool))
    similar = similar[:_MOST_NAMES]
    answer = f"Error: Tool '{name}' is not registered."
    if similar:
        answer += f" Similar ones are: {', '.join(similar)}."
    optional = [groups[tool] for tool in similar if groups[tool] != "core"]
    if optional and "use_tools" in groups:
        answer += f" Call use_tools with the group '{optional[0]}' to see what they take."
    return answer
