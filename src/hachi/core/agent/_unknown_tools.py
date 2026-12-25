"""Answer a call of a tool that doesn't exist."""

from __future__ import annotations

import re
from collections import Counter
from typing import TYPE_CHECKING

from hachi.core.storage import read_words

if TYPE_CHECKING:
    from collections.abc import Collection, Mapping

_MOST_NAMES = 5
_BETWEEN_WORDS = re.compile(r"_|(?<=[a-z])(?=[A-Z])")
_LEAST_LETTERS = 4
_FIRST_WORD = 0.5  # How much it counts, beside the others.
_IN_TEXT = 0.4  # How much a word in a description counts, beside one in a name.


def answer_unknown_tool(
    name: str, groups: Mapping[str, str], descriptions: Mapping[str, str]
) -> str:
    """Tell a model that guessed the *name* of a tool which similar ones there are (BB-844).

    A tool also fits if its description has a word of the guessed name, such as "reminder" for
    a schedule. A word in the name counts more, and so does one that few tools have. The first
    word counts least, because "list" and "set" don't say what a tool is about. The one of
    schedule_task does, as in create_schedule (BB-877).

    Args:
        name: What the model called.
        groups: The group of each tool, by its name. The model may not have seen the tools
            outside of the group ``core``.
        descriptions: What each tool does, by its name.
    """
    words = _split_name(name)
    in_names = {tool: _find_words(words, _split_name(tool)) for tool in groups}
    in_texts = {tool: _find_words(words, read_words(descriptions.get(tool, ""))) for tool in groups}
    shared = Counter(word for held in in_texts.values() for word in held)
    shared += Counter(word for held in in_names.values() for word in held)
    weights = dict.fromkeys(words, 1.0)
    if len(words) > 1 and not _is_topic(words[0], groups):
        weights[words[0]] = _FIRST_WORD
    scores = {
        tool: sum(weights[word] + 1 / shared[word] for word in in_names[tool])
        + sum(weights[word] * _IN_TEXT + 1 / shared[word] for word in in_texts[tool])
        for tool in groups
    }
    similar = sorted(filter(scores.get, scores), key=lambda tool: (-scores[tool], tool))
    similar = similar[:_MOST_NAMES]
    answer = f"Error: Tool '{name}' is not registered."
    if not similar:
        return answer
    can_unlock = "use_tools" in groups
    shown = [
        f"{tool} (group '{groups[tool]}')" if can_unlock and groups[tool] != "core" else tool
        for tool in similar
    ]
    answer += f" Similar ones are: {', '.join(shown)}."
    if shown != similar:
        answer += " To see what a tool takes, call use_tools with its group."
    return answer


def _is_topic(word: str, tools: Collection[str]) -> bool:
    """Return whether a word is mostly the last one in the names of tools that have it."""
    names = [_split_name(tool) for tool in tools]
    ends = sum(bool(_find_words([word], name[-1:])) for name in names)
    return ends * 2 > sum(bool(_find_words([word], name)) for name in names)


def _split_name(name: str) -> list[str]:
    return read_words(_BETWEEN_WORDS.sub(" ", name))


def _find_words(words: Collection[str], held: Collection[str]) -> list[str]:
    """Return those of *words* that are in *held*, also as a plural."""
    return [word for word in words if any(_is_same(word, other) for other in held)]


def _is_same(word: str, other: str) -> bool:
    short, long = sorted((word, other), key=len)
    return word == other or (len(short) >= _LEAST_LETTERS and long in (f"{short}s", f"{short}es"))
