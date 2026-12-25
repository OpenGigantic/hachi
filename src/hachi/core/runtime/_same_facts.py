"""Tell whether two saved facts say the same.

Two rules, because they lead to different things: a copy is deleted together with its fact, so
nothing may differ. A fact with the same words is only named, and the user decides.
"""

from __future__ import annotations

import re

from hachi.core.storage import find_words, read_words

# In a fact, which is about the user now. The "s" is that of "user's".
_SAY_NOTHING = frozenset({"user", "s", "now", "currently"})
_HARMLESS = frozenset({"a", "an", "currently", "now", "the", "user", "user's"})
_AROUND_A_WORD = ".,;:!?()[]\"'\u201c\u201d\u3002"
_IS = re.compile(r"\b(is|are|was|were)\b", re.IGNORECASE)


def read_content(text: str) -> list[str]:
    """Return the words of a fact that say something, in order, each once."""
    return [word for word in read_words(text) if word not in _SAY_NOTHING]


def is_copy(one: str, other: str) -> bool:
    """Return whether two facts say the same in the same words, signs, and order.

    "from Rome to Paris" isn't "to Rome from Paris", and "A+" isn't "A-" (BB-848, BB-899).
    Only the two sides of an "is" can change places, as in "Dr. Rao is the dentist".
    """
    (left, verb, right), others = _read_sides(one), _read_sides(other)
    return bool(left or right) and others in ((left, verb, right), (right, verb, left))


def has_same_words(one: str, other: str) -> bool:
    """Return whether two facts have the same words in any order, also in another form."""
    words, others = read_content(one), read_content(other)
    return bool(words) and find_words(other, words) == words and find_words(one, others) == others


def _read_sides(text: str) -> tuple[list[str], str, list[str]]:
    """Return the words before the first "is" of a fact, its form, and the words behind it."""
    left, verb, right = (*_IS.split(text.lower().replace("\u2019", "'"), maxsplit=1), "", "")[:3]
    return _read_all(left), verb, _read_all(right)


def _read_all(text: str) -> list[str]:
    """Return every word with the signs in it, without those that change nothing."""
    words = (word.strip(_AROUND_A_WORD) for word in text.split())
    return [word for word in words if word and word not in _HARMLESS]
