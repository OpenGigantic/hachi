"""Tell whether a saved fact is a copy of another, which is deleted together with it.

So nothing may differ. A fact that only has the same words is named, and the user decides.
"""

from __future__ import annotations

import re

_HARMLESS = frozenset({"a", "an", "currently", "now", "the", "user", "user's"})
_AROUND_A_WORD = ".,;:!?()[]\"'\u201c\u201d\u3002"
_IS = re.compile(r"\b(is|are|was|were)\b", re.IGNORECASE)


def is_copy(one: str, other: str) -> bool:
    """Return whether two facts say the same in the same words, signs, and order.

    "from Rome to Paris" isn't "to Rome from Paris", and "A+" isn't "A-" (BB-848, BB-899).
    Only the two sides of an "is" can change places, as in "Dr. Rao is the dentist".
    """
    (left, verb, right), others = _read_sides(one), _read_sides(other)
    return bool(left or right) and others in ((left, verb, right), (right, verb, left))


def _read_sides(text: str) -> tuple[list[str], str, list[str]]:
    """Return the words before the first "is" of a fact, its form, and the words behind it."""
    left, verb, right = (*_IS.split(text.lower().replace("\u2019", "'"), maxsplit=1), "", "")[:3]
    return _read_all(left), verb, _read_all(right)


def _read_all(text: str) -> list[str]:
    """Return every word with the signs in it, without those that change nothing."""
    words = (word.strip(_AROUND_A_WORD) for word in text.split())
    return [word for word in words if word and word not in _HARMLESS]
