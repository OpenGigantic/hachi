"""Keyword search with SQLite FTS5: how text is split into words, and how a query is written.

The stores that search text share these, so a word is split the same way when it is
stored and when it is searched for.
"""

from __future__ import annotations

import unicodedata
from collections import Counter
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Iterable

# Words in any script, with English word endings removed. The `unicode61` default leaves
# out combining marks, which breaks a word at each vowel sign in Hindi, Tamil, and others.
FTS_TOKENIZER = "porter unicode61 categories 'L* N* Co Mn Mc'"

# A pasted document can hold thousands of words. The first and last ones hold the request.
_MAX_TERMS = 64

# Words too common to tell texts apart. A query made only of these finds nothing.
_STOPWORDS = frozenset(
    {
        "a",
        "about",
        "an",
        "and",
        "are",
        "as",
        "at",
        "be",
        "by",
        "can",
        "could",
        "did",
        "do",
        "does",
        "for",
        "from",
        "had",
        "has",
        "have",
        "how",
        "i",
        "if",
        "in",
        "into",
        "is",
        "it",
        "its",
        "me",
        "my",
        "of",
        "on",
        "or",
        "our",
        "should",
        "so",
        "than",
        "that",
        "the",
        "their",
        "them",
        "then",
        "there",
        "these",
        "they",
        "this",
        "to",
        "was",
        "we",
        "were",
        "what",
        "when",
        "where",
        "which",
        "who",
        "whom",
        "why",
        "will",
        "with",
        "would",
        "you",
        "your",
    }
)


def _words(text: str) -> list[str]:
    """Split *text* into lowercase words the way ``FTS_TOKENIZER`` does."""
    kept = (char if unicodedata.category(char)[0] in "LNM" else " " for char in text)
    return "".join(kept).lower().split()


def read_words(text: str) -> list[str]:
    """Return the words of *text* that tell it from others, in order, each once."""
    return [word for word in dict.fromkeys(_words(text)) if word not in _STOPWORDS]


def find_words(text: str, words: Iterable[str]) -> list[str]:
    """Return those of *words* that *text* holds, also in another form.

    Args:
        text: The text to look in.
        words: Lowercase words, as :func:`read_words` returns them.
    """
    lowered = text.lower()
    return [word for word in words if _stem(word) in lowered]


def _stem(word: str) -> str:
    """Shorten a word, which then also finds its other forms, such as "moved" for "moving"."""
    return word[: max(4, len(word) - 3)]


def match_any_word(query: str) -> str:
    """Build an FTS5 MATCH expression that finds texts sharing any meaningful word.

    FTS5 treats words separated by spaces as AND, so a question would need every word,
    including "what" and "the", in one text (BB-137). This quotes each remaining word and
    joins them with OR, and BM25 then ranks the texts that share more and rarer words first.

    Args:
        query: The text to search for.

    Returns:
        The MATCH expression, or an empty string when no meaningful word is left.
    """
    terms = read_words(query)
    if len(terms) > _MAX_TERMS:
        half = _MAX_TERMS // 2
        terms = [*terms[:half], *terms[-half:]]
    return " OR ".join(f'"{term}"' for term in terms)


def find_excerpt(text: str, query: str, size: int) -> str:
    """Cut *text* to the part that shares the most different words with *query*.

    Args:
        text: The text to cut.
        query: What the reader is looking for.
        size: The longest excerpt to return, without the marks that show a cut.

    Returns:
        The whole text when it fits, otherwise the excerpt with ``...`` at each cut.
    """
    if len(text) <= size:
        return text
    lowered = text.lower()
    stems = {_stem(word) for word in read_words(query)}
    found = sorted((at, stem) for stem in stems for at in _positions(lowered, stem))
    best_start, best_count, last = 0, 0, 0
    nearby: Counter[str] = Counter()
    for start, first_stem in found:
        while last < len(found) and found[last][0] < start + size // 2:
            nearby[found[last][1]] += 1
            last += 1
        if len(+nearby) > best_count:
            best_start, best_count = start, len(+nearby)
        nearby[first_stem] -= 1
    start = max(0, min(best_start - size // 4, len(text) - size))
    end = start + size
    return f"{'...' if start else ''}{text[start:end].strip()}{'...' if end < len(text) else ''}"


def _positions(text: str, word: str) -> list[int]:
    """Return where *word* starts in *text*, at most 50 places."""
    places: list[int] = []
    at = text.find(word)
    while at >= 0 and len(places) < 50:
        places.append(at)
        at = text.find(word, at + len(word))
    return places
