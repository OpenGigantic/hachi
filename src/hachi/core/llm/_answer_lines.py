"""Splits a streamed answer into lines where its format does, and nowhere else."""

from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Iterable, Iterator

# JSON allows these in a text, and Python and httpx take them for the end of a line.
_NOT_LINE_ENDS = {
    character.encode(): b"\\u%04x" % ord(character) for character in "\x85\u2028\u2029"
}


def split_lines(pieces: Iterable[bytes]) -> Iterator[bytes]:
    """Yield each line with its end, as soon as all of it has arrived.

    A character that a reader could take for the end of a line is escaped as in JSON.

    Args:
        pieces: The answer, in pieces that can end anywhere.
    """
    held = b""
    for piece in pieces:
        lines = (held + piece).splitlines(keepends=True)
        # After "\r", the "\n" that belongs to it can still be on its way.
        held = lines.pop() if lines and not lines[-1].endswith(b"\n") else b""
        yield from map(_escape, lines)
    if held:
        yield _escape(held)


def _escape(line: bytes) -> bytes:
    for character, escaped in _NOT_LINE_ENDS.items():
        line = line.replace(character, escaped)
    return line
