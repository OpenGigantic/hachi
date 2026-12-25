"""Keyword search with SQLite FTS5: how text is split into words, and how a query is written.

The stores that search text share these, so a word is split the same way when it is
stored and when it is searched for.
"""

from __future__ import annotations

import re
import unicodedata
from collections import Counter
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Collection, Iterable, Iterator

# Words in any script, with English word endings removed. The `unicode61` default leaves
# out combining marks, which breaks a word at each vowel sign in Hindi, Tamil, and others.
FTS_TOKENIZER = "porter unicode61 categories 'L* N* Co Mn Mc'"

# Scripts without spaces between words, and Korean, which writes a word and its endings as one.
# FTS5 takes a sentence of them for one word, so they are stored as short overlapping pieces.
_SYLLABLES = (
    "\u3005-\u3007\u3040-\u30ff\u31f0-\u31ff\uff66-\uff9f"  # Japanese
    "\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff\U00020000-\U0003ffff"  # Chinese
    "\uac00-\ud7a3"  # Korean
)
_LETTERS = (
    "\u0e00-\u0eff"  # Thai and Lao
    "\u1000-\u109f\ua9e0-\ua9ff\uaa60-\uaa7f"  # Burmese
    "\u1780-\u17ff"  # Khmer
)
_UNSPACED = re.compile(f"[{_SYLLABLES}]+|[{_LETTERS}]+")
# Characters in a piece. On questions about 488 passages of Belebele, 2 and 3 found the most.
_SYLLABLES_IN_PIECE = 2
_LETTERS_IN_PIECE = 3

# A pasted document can hold thousands of words. The first and last ones hold the request.
_MAX_TERMS = 64

_LEAST_LETTERS = 4  # What is left of a word when its other forms are looked for.
_LEAST_LETTERS_INSIDE = 6  # Those of a word that is also looked for inside other words.

_LEAST_SHARE = 0.6  # Of the words of a query, for a text that is about the same.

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


def _piece_size(run: str) -> int:
    return _SYLLABLES_IN_PIECE if re.match(f"[{_SYLLABLES}]", run) else _LETTERS_IN_PIECE


def split_unspaced(text: str) -> str:
    """Write text without spaces as overlapping pieces, so that any part of it can be found.

    Stored text has to go through this for :func:`match_any_word` to find a part of a
    sentence in Chinese, Japanese, Korean, Thai, Lao, Khmer, or Burmese (BB-401).

    Args:
        text: The text to store.

    Returns:
        The text with a piece from each character on. Other scripts stay as they are.
    """

    def write_pieces(run: re.Match[str]) -> str:
        size = _piece_size(run[0])
        return f" {' '.join(run[0][at : at + size] for at in range(len(run[0])))} "

    return _UNSPACED.sub(write_pieces, text)


def split_unspaced_words(text: str) -> str:
    """Return the words that :func:`split_unspaced` changes, already split.

    Args:
        text: The text to store.

    Returns:
        The words, or an empty string when none is in such a script.
    """
    if not _UNSPACED.search(text):
        return ""
    return split_unspaced(" ".join(word for word in text.split() if _UNSPACED.search(word)))


def read_words(text: str) -> list[str]:
    """Return the words of *text* that tell it from others, in order, each once.

    Text without spaces becomes the pieces that :func:`split_unspaced` stores.
    """
    terms = dict.fromkeys(term for word in _words(text) for term in _split_word(word))
    return [term for term in terms if term not in _STOPWORDS]


def find_words(text: str, words: Iterable[str]) -> list[str]:
    """Return those of *words* that *text* holds, also in another form.

    Args:
        text: The text to look in.
        words: Lowercase words, as :func:`read_words` returns them.
    """
    lowered = text.lower()
    return [word for word in words if _holds(lowered, word)]


def holds_most(text: str, words: Collection[str]) -> bool:
    """Return whether *text* has at least three of five of *words*, also in another form."""
    return bool(words) and len(find_words(text, words)) >= _LEAST_SHARE * len(words)


def _holds(text: str, word: str) -> bool:
    """Return whether a lowercase text has a form of *word*.

    A long word also counts inside another one, such as "allergy" in the German "Nussallergie".
    A short one doesn't, because "cat" is in "vacation" (BB-875).
    """
    if _UNSPACED.search(word):
        return word in text
    if len(word) >= _LEAST_LETTERS_INSIDE and word[: max(5, len(word) - 3)] in text:
        return True
    is_whole = len(word) < _LEAST_LETTERS or word.isdigit()
    ending = r"(?:e?s)?(?![^\W_])" if is_whole else ""
    start = re.escape(word if is_whole else _stem(word))
    return bool(re.search(rf"(?<![^\W_]){start}{ending}", text))


def _stem(word: str) -> str:
    """Shorten a word, which then also finds its other forms, such as "allergic" for "allergy"."""
    return word[: max(_LEAST_LETTERS, len(word) - 3)]


def _split_word(word: str) -> Iterator[str]:
    """Yield the pieces of a word, and the parts between them, such as a name in Latin letters."""
    end = 0
    for run in _UNSPACED.finditer(word):
        yield from filter(None, [word[end : run.start()]])
        size = _piece_size(run[0])
        yield from (run[0][at : at + size] for at in range(max(1, len(run[0]) - size + 1)))
        end = run.end()
    yield from filter(None, [word[end:]])


def _quote(term: str) -> str:
    # A part that is shorter than a piece is the start of one.
    is_start = _UNSPACED.match(term) and len(term) < _piece_size(term)
    return f'"{term}"{"*" if is_start else ""}'


def match_any_word(query: str) -> str:
    """Build an FTS5 MATCH expression that finds texts sharing any meaningful word.

    FTS5 treats words separated by spaces as AND, so a question would need every word,
    including "what" and "the", in one text (BB-137). This quotes each remaining word and
    joins them with OR, and BM25 then ranks the texts that share more and rarer words first.
    Text without spaces becomes the pieces that :func:`split_unspaced` stores.

    Args:
        query: The text to search for.

    Returns:
        The MATCH expression, or an empty string when no meaningful word is left.
    """
    terms = read_words(query)
    if len(terms) > _MAX_TERMS:
        half = _MAX_TERMS // 2
        terms = [*terms[:half], *terms[-half:]]
    return " OR ".join(map(_quote, terms))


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
