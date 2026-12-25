"""Tell whether a text has a word, also in another form, such as "allergic" for "allergy".

Forgetting uses it to find what says the same. A word that only looks like another one, such as
"cat" in "vacation", must not count, because a message about something else would go too.
"""

from __future__ import annotations

import re
from typing import TYPE_CHECKING

from hachi.core.storage._full_text import is_unspaced, split_words

if TYPE_CHECKING:
    from collections.abc import Collection, Iterable, Iterator

_LEAST_SHARE = 0.6  # Of the words of a query, for a text that is about the same.
_LEAST_LETTERS = 4  # What is left of a word when its other forms are looked for.
_LEAST_LETTERS_INSIDE = 6  # Those of a word that is also looked for inside other words.
_LEAST_LETTERS_BEFORE = 3  # In front of the last part of a compound.
_LEAST_DIGITS = 4  # Of a number that can also be written in groups.

_LETTERS_OR_DIGITS = re.compile(r"\d+|\D+")
_NUMBER = re.compile(r"\d+(?:[ .,'/()-]{1,2}\d+)*")
_SHORT_ENDING = re.compile(r"e?s|ing|ed")
_ENDING_AFTER_DOUBLE = re.compile(r"ing|ed|er|y|ies")  # As in "running" and "doggy".
# German, Dutch, Danish, Norwegian, and Swedish write several words as one, as in "Türcode".
_HAS_COMPOUNDS = re.compile(
    r"[äöüßåøæ]|\b(?:der|das|dem|des|ist|und|ein|eine|mein|meine|ich|nicht|het|een|mijn|det|och)\b"
)
_ARABIC_ARTICLE = re.compile("[\u0648\u0641\u0628\u0643]?\u0627\u0644(?=..)")


def find_words(text: str, words: Iterable[str]) -> list[str]:
    """Return those of *words* that *text* holds, also in another form.

    Args:
        text: The text to look in.
        words: Lowercase words, as :func:`~hachi.core.storage.read_words` returns them.
    """
    lowered, words = text.lower(), list(words)
    held = frozenset(_read_parts(lowered))
    numbers = _read_numbers(lowered)
    joined = {word for group in _join_digits(words) if "".join(group) in numbers for word in group}
    has_compounds = bool(_HAS_COMPOUNDS.search(lowered))

    def _is_held(word: str) -> bool:
        if word.isdigit():
            return word in numbers or word in joined
        if is_unspaced(word):
            return word in lowered
        return word in held or any(
            _is_form(word, other) or (has_compounds and _ends_compound(word, other))
            for other in held
        )

    return [word for word in words if _is_held(word)]


def holds_most(text: str, words: Collection[str]) -> bool:
    """Return whether *text* has at least three of five of *words*, also in another form."""
    return bool(words) and len(find_words(text, words)) >= _LEAST_SHARE * len(words)


def _read_parts(text: str) -> Iterator[str]:
    """Yield each word, and its parts if it has digits, such as "pin" in "pin7781"."""
    for word in split_words(text):
        bare = _ARABIC_ARTICLE.sub("", word, count=1) if _ARABIC_ARTICLE.match(word) else word
        yield from (word, bare)
        if any(map(str.isdigit, word)):
            yield from _LETTERS_OR_DIGITS.findall(word)


def _read_numbers(text: str) -> frozenset[str]:
    """Return the numbers in a text, and "1000" for "1,000" and "5550142" for "555-0142"."""
    found: set[str] = set()
    for number in _NUMBER.findall(text):
        groups = re.split(r"\D+", number)
        found.update(groups)
        if len("".join(groups)) >= _LEAST_DIGITS:
            found.add("".join(groups))
    return frozenset(found)


def _join_digits(words: list[str]) -> Iterator[list[str]]:
    """Yield the numbers that stand next to each other, which a text can write as one."""
    group: list[str] = []
    for word in [*words, ""]:
        if word.isdigit():
            group.append(word)
            continue
        if len(group) > 1 and len("".join(group)) >= _LEAST_DIGITS:
            yield group
        group = []


def _is_form(word: str, other: str) -> bool:
    """Return whether two words are forms of one, or a long one is inside the other."""
    if other.isdigit():
        return False
    if _is_simple_form(word, other) or _is_simple_form(other, word):
        return True
    if len(word) < _LEAST_LETTERS or len(other) < _LEAST_LETTERS:
        return False
    if other.startswith(word[: max(_LEAST_LETTERS, len(word) - 3)]):
        return True
    return len(word) >= _LEAST_LETTERS_INSIDE and (
        word[: max(_LEAST_LETTERS_INSIDE, len(word) - 2)] in other
    )


def _is_simple_form(short: str, long: str) -> bool:
    """Return whether one word is another with a common ending, such as "dog" and "doggy"."""
    if short.endswith("y") and long == f"{short[:-1]}ies":
        return True
    if not long.startswith(short) or len(short) < 2:
        return False
    ending = long[len(short) :]
    if ending[:1] == short[-1]:
        return bool(_ENDING_AFTER_DOUBLE.fullmatch(ending[1:]))
    return bool(_SHORT_ENDING.fullmatch(ending)) or (ending == "d" and short.endswith("e"))


def _ends_compound(word: str, other: str) -> bool:
    return (
        len(word) >= _LEAST_LETTERS_BEFORE
        and other.endswith(word)
        and len(other) >= len(word) + _LEAST_LETTERS_BEFORE
    )
