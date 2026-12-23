"""Turn a Markdown answer into what a chat service shows, in parts that it accepts.

Models answer in Markdown. Chat services cut or reject a long message, and most of them
show Markdown symbols as they are. ``parse_markdown`` reads an answer as plain text with
styled spans, and ``split_text`` cuts it into parts, each ready to send.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Literal, TypeVar

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator, Mapping

Style = Literal["bold", "italic", "strike", "code", "block", "link"]
Part = TypeVar("Part")

_FENCE = re.compile(r"^\s*(`{3,}|~{3,})[^`]*$")
_HEADING = re.compile(r"^\s{0,3}#{1,6}\s+(.+?)\s*#*$")
_BULLET = re.compile(r"^(\s*)[-*+]\s+(?=\S)")
_TABLE_ROW = re.compile(r"^\s*\|.*\|\s*$")
# The groups of ``_INLINE`` whose text can hold more styles.
_NESTING: Mapping[str, Style] = {
    "link": "link",
    "bold": "bold",
    "italic": "italic",
    "strike": "strike",
}
_BLANK = re.compile(r"\s+\Z|\s*\n| (?=\S)")
_INLINE = re.compile(
    r"""
      \\(?P<literal>[\\`*_~\[\]()#>|!.+-])
    | (?P<ticks>`+)(?P<code>.+?)(?P=ticks)(?!`)
    | !?\[(?P<label>[^\[\]]+)\]\((?P<link>https?://[^\s()]{1,1000}(?:\([^\s()]{0,100}\))?)\)
    | \*\*(?=\S)(?P<bold>.+?)(?<=\S)\*\*(?!\*)
    | ~~(?=\S)(?P<strike>.+?)(?<=\S)~~
    | (?<![\w*])(?P<mark>[*_])(?=[^\s*_])(?P<italic>.+?)(?<=\S)(?P=mark)(?![\w*])
    """,
    re.VERBOSE,
)


@dataclass(frozen=True, slots=True)
class Span:
    """A styled stretch of a text, from ``start`` up to ``end``; ``url`` is a link's target."""

    start: int
    end: int
    style: Style
    url: str = ""


@dataclass(frozen=True, slots=True)
class StyledText:
    """A text without Markdown symbols, and the styles of its parts, outer spans first."""

    text: str
    spans: tuple[Span, ...] = ()

    def cut(self, start: int, end: int) -> StyledText:
        """Return the text from ``start`` up to ``end`` with the styles that reach into it."""
        spans = (
            Span(max(span.start, start) - start, min(span.end, end) - start, span.style, span.url)
            for span in self.spans
            if span.start < end and span.end > start
        )
        return StyledText(self.text[start:end], tuple(spans))


@dataclass(frozen=True, slots=True)
class Symbols:
    """How a chat service writes styles inside a message.

    Attributes:
        bold: The symbol on both sides of bold text.
        italic: The symbol on both sides of italic text.
        strike: The symbol on both sides of struck text.
        link: What stands before and after a link's text, with ``{url}`` for its target.
        escapes: The characters that the service reads as control characters, and what to
            write for each.
    """

    bold: str
    italic: str
    strike: str
    link: tuple[str, str]
    escapes: Mapping[str, str] = field(default_factory=dict)

    def around(self, span: Span) -> tuple[str, str]:
        """Return what to write before and after a span."""
        if span.style == "link":
            before, after = self.link
            return before.replace("{url}", span.url), after.replace("{url}", span.url)
        if span.style == "block":
            return "```\n", "\n```"
        symbol = {"bold": self.bold, "italic": self.italic, "strike": self.strike, "code": "`"}
        return symbol[span.style], symbol[span.style]


WHATSAPP = Symbols(bold="*", italic="_", strike="~", link=("", " ({url})"))
SLACK = Symbols(
    bold="*",
    italic="_",
    strike="~",
    link=("<{url}|", ">"),
    escapes={"&": "&amp;", "<": "&lt;", ">": "&gt;"},
)
DISCORD = Symbols(bold="**", italic="*", strike="~~", link=("[", "]({url})"))


def parse_markdown(markdown: str) -> StyledText:
    """Read Markdown as plain text with styles.

    A heading becomes a bold line, a list item starts with a bullet, and a table keeps its
    columns in a code block. Everything else that isn't a style stays as it is.
    """
    text = ""
    spans: list[Span] = []
    for style, content in _blocks(markdown.split("\n")):
        line = StyledText(content) if style == "block" else _inline(content)
        start = len(text)
        if style and content:
            spans.append(Span(start, start + len(line.text), style))
        spans += [Span(s.start + start, s.end + start, s.style, s.url) for s in line.spans]
        text += line.text + "\n"
    # Symbols alone, such as an empty code block, stay as they are: a message needs text.
    return StyledText(text[:-1], tuple(spans)) if text.strip() else StyledText(markdown)


def split_text(
    text: StyledText, limit: int, render: Callable[[StyledText], tuple[Part, int]]
) -> Iterator[Part]:
    """Cut a text into rendered parts within a limit, at a paragraph, line, or word if possible.

    Args:
        text: The text to cut.
        limit: The most characters that one part may have, counted as UTF-16 code units.
        render: Returns a part as the service takes it, and its length in the same units.

    Yields:
        The parts in order. A text without any letters or symbols has none.
    """
    start = _skip_space(text.text, 0)
    while start < len(text.text):
        size = limit
        while True:
            end = _break_before(text.text, start, size)
            part, length = render(text.cut(start, end))
            if length <= limit or size == 1:
                break
            size = max(size - (length - limit), size // 2)
        yield part
        start = _skip_space(text.text, end)


def split_plain(text: str, limit: int) -> list[str]:
    """Cut a text without styles into parts within a limit."""

    def render(part: StyledText) -> tuple[str, int]:
        return part.text, utf16_length(part.text)

    return list(split_text(StyledText(text), limit, render))


def split_with_symbols(markdown: str, limit: int, symbols: Symbols) -> list[str]:
    """Cut a Markdown answer into parts that style their text with a service's own symbols."""

    def render(part: StyledText) -> tuple[str, int]:
        written = _with_symbols(part, symbols)
        return written, utf16_length(written)

    return list(split_text(parse_markdown(markdown), limit, render))


def utf16_length(text: str) -> int:
    """Return the length in UTF-16 code units, the strictest way that a service may count."""
    return len(text) + sum(character > "\uffff" for character in text)


def _blocks(lines: list[str]) -> Iterator[tuple[Style | None, str]]:
    """Yield each line, or each code block or table as one, with the style of the whole."""
    at = 0
    while at < len(lines):
        line = lines[at]
        end = at + 1
        if fence := _FENCE.match(line):
            while end < len(lines) and not lines[end].strip().startswith(fence[1]):
                end += 1
            yield "block", "\n".join(lines[at + 1 : end])
            end += 1
        elif all(_TABLE_ROW.match(row) for row in lines[at : at + 2]):
            while end < len(lines) and _TABLE_ROW.match(lines[end]):
                end += 1
            yield "block", "\n".join(lines[at:end])
        elif heading := _HEADING.match(line):
            yield "bold", heading[1].replace("**", "")
        else:
            yield None, _BULLET.sub(r"\1• ", line)
        at = end


def _inline(source: str) -> StyledText:
    """Read the styles inside one line."""
    text = ""
    spans: list[Span] = []
    done = 0
    for match in _INLINE.finditer(source):
        text += source[done : match.start()]
        done = match.end()
        start = len(text)
        group = match.lastgroup or ""
        if group == "literal":
            text += match["literal"]
        elif group == "code":
            text += match["code"]
            spans.append(Span(start, len(text), "code"))
        elif group == "link" and match["label"] == match["link"]:
            text += match["link"]
        elif group in _NESTING:
            inner = _inline(match["label"] if group == "link" else match[group])
            text += inner.text
            spans.append(Span(start, len(text), _NESTING[group], match["link"] or ""))
            spans += [Span(s.start + start, s.end + start, s.style, s.url) for s in inner.spans]
    return StyledText(text + source[done:], tuple(spans))


def _with_symbols(part: StyledText, symbols: Symbols) -> str:
    """Write a service's symbols around the styled text."""
    before: dict[int, str] = {}
    after: dict[int, str] = {}
    for span in part.spans:
        opening, closing = symbols.around(span)
        before[span.start] = before.get(span.start, "") + opening
        after[span.end] = closing + after.get(span.end, "")
    written = ""
    for at, character in enumerate(part.text):
        written += after.get(at, "") + before.get(at, "")
        written += symbols.escapes.get(character, character)
    return written + after.get(len(part.text), "")


def _break_before(text: str, start: int, size: int) -> int:
    """Return where to end a part that starts at ``start`` and has at most ``size`` units."""
    end = start
    while end < len(text) and size > 0:
        size -= 2 if text[end] > "\uffff" else 1
        end += size >= 0
    if end == len(text) or end == start:
        return max(end, start + 1)
    for separator in ("\n\n", "\n", " "):
        cut = text.rfind(separator, start + (end - start) // 2, end + 1)
        if cut > start:
            return cut
    return end


def _skip_space(text: str, start: int) -> int:
    """Return where the next part starts: after blank lines, but before a line's indentation."""
    blank = _BLANK.match(text, start)
    return blank.end() if blank else start
