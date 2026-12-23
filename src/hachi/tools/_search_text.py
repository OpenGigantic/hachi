"""Bring what a person searches for, and what a program saved, into the same form."""

from __future__ import annotations

import html
import re
import unicodedata

# Signs that a word processor writes in its own way, and marks that nobody sees.
_ONE_FORM = str.maketrans(
    {
        "\u2018": "'",
        "\u2019": "'",
        "\u201c": '"',
        "\u201d": '"',
        "\u201e": '"',
        **dict.fromkeys("\u00ad\u200b\u2060\ufeff"),
    }
)
# Word writes a sign for older programs right after a character's number. A Mac writes a space
# there, and the sign after it is the next character.
_RTF_CHARACTER = re.compile(r"\\'([0-9a-fA-F]{2})|\\u(-?\d{1,5})(?:\\'[0-9a-fA-F]{2}| ?\??)")
_RTF_CONTROL = re.compile(r"\\[a-zA-Z]+-?\d* ?|[{}]|\\$")
_ALTERNATIVES = re.compile(r"([^{}]*)\{([^{}]*,[^{}]*)\}([^{}]*)")


def fold(text: str) -> str:
    """Return *text* in the form in which two spellings of a word are the same."""
    return unicodedata.normalize("NFC", text.translate(_ONE_FORM)).casefold()


def split_words(words: str) -> tuple[str, ...]:
    """Return the words to look for. Quotation marks around them don't count."""
    return tuple(fold(words).replace('"', " ").split())


def plain_line(line: str, suffix: str) -> str:
    """Return the text of a line without the codes of RTF or HTML.

    Args:
        line: A line of the file.
        suffix: The end of the file's name, such as ``.rtf``.
    """
    if suffix in {".html", ".htm"}:
        return html.unescape(line)
    if suffix == ".rtf":
        return _RTF_CONTROL.sub("", _RTF_CHARACTER.sub(_read_rtf_character, line))
    return line


def _read_rtf_character(code: re.Match[str]) -> str:
    if code[1]:
        return bytes.fromhex(code[1]).decode("cp1252", errors="replace")
    return chr(int(code[2]) % 0x10000)  # RTF writes the upper half as negative numbers.


def read_patterns(name: str) -> tuple[str, ...]:
    """Return the patterns of file names that *name* means, for ``fnmatch``.

    ``*.jpg, *.png`` and ``*.{jpg,png}`` are two patterns. A comma in a name without a
    wildcard belongs to the name.
    """
    text = fold(name).replace('"', "").strip()
    alternatives = _ALTERNATIVES.fullmatch(text)
    parts = [part.strip() for part in text.split(",")]
    if alternatives:
        start, middle, end = alternatives.groups()
        parts = [f"{start}{part.strip()}{end}" for part in middle.split(",")]
    elif not all(part.startswith(".") or re.search(r"[*?]", part) for part in parts):
        parts = [text]
    return tuple(_as_pattern(re.sub(r"^(\.?/|\*\*/)+", "", part)) for part in parts)


def _as_pattern(text: str) -> str:
    text = text.replace("[", "[[]")  # A name can hold brackets.
    return text if re.search(r"[*?]", text) else f"*{text}*"
