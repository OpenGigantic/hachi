"""Query tokenization, the Pass-3 block sets, and the token estimate."""

import re

_NONWORD_RE = re.compile(r"[^\w]")

# Common English function words that add noise to skill queries.
_STOPWORDS: frozenset[str] = frozenset(
    {
        "a",
        "an",
        "the",
        "is",
        "are",
        "was",
        "were",
        "be",
        "been",
        "being",
        "i",
        "we",
        "you",
        "he",
        "she",
        "it",
        "they",
        "them",
        "their",
        "this",
        "that",
        "these",
        "those",
        "and",
        "or",
        "but",
        "not",
        "no",
        "nor",
        "so",
        "for",
        "with",
        "from",
        "to",
        "at",
        "in",
        "on",
        "by",
        "of",
        "as",
        "can",
        "could",
        "will",
        "would",
        "should",
        "may",
        "might",
        "must",
        "do",
        "does",
        "did",
        "have",
        "has",
        "had",
        "what",
        "how",
        "when",
        "where",
        "who",
        "why",
        "please",
        "help",
        "me",
        "my",
        "your",
    }
)

# Minimum token length to index/query (excludes single-char noise).
_MIN_TOKEN_LEN = 2

# Minimum length for a token to act as a PREFIX source (distinct from
# _MIN_TOKEN_LEN, which governs exact-match indexing). A 2-3 char indexed token
# (e.g. "cap" from the keyword "market cap") over-matches as a prefix of unrelated
# longer words (e.g. "capacitor"), producing false positives on negative probes.
# Exact-match indexing via _MIN_TOKEN_LEN is unaffected: short exact keywords like
# "qr" still work; only prefix-matching eligibility is raised.
_MIN_PREFIX_SOURCE_LEN = 4


def _tokenize(text: str) -> list[str]:
    """Lowercase, strip punctuation, split into words, remove stopwords.

    Indexes node name + keywords as individual tokens for BM25 retrieval.
    Omits stopwords so short function words don't pollute query matching.
    """
    tokens = _NONWORD_RE.sub(" ", text.lower()).split()
    return [t for t in tokens if len(t) >= _MIN_TOKEN_LEN and t not in _STOPWORDS]


# Upper bound (in estimated tokens) on a node's ::dense block. The dense block is
# the Pass-2 routing summary; if it grows into a paragraph it defeats the format.
DENSE_TOKEN_BUDGET = 30

# Default heavy blocks rendered by a Pass-3 load when the agent does not request
# a specific subset. Execution-critical content only: low-value asides (note,
# example, reference) are opt-in to keep loads lean.
DEFAULT_LOAD_BLOCKS: tuple[str, ...] = (
    "warning",
    "full",
    "steps",
    "code",
    "table",
    "assertions",
)

# Every renderable block, in stable priority order. Requesting "all" expands to this.
ALL_BLOCKS: tuple[str, ...] = (
    "warning",
    "dense",
    "summary",
    "full",
    "steps",
    "code",
    "table",
    "list",
    "example",
    "note",
    "reference",
    "assertions",
    "edges",
)


def estimate_tokens(text: str) -> int:
    """Cheap, deterministic token estimate (~4 chars/token).

    Used for the Pass-2 block-cost manifest and the token-savings benchmark.
    Intentionally dependency-free so it works identically in CI and offline.

    Args:
        text: The string to measure.

    Returns:
        An approximate token count (minimum 1 for any non-empty string).
    """
    if not text:
        return 0
    return max(1, len(text) // 4)
