"""Compare names as disks do, so that another spelling doesn't open what is closed."""

from __future__ import annotations

import sys
import unicodedata

_IGNORES_CASE = sys.platform in {"darwin", "win32"}
# HFS+, the older disk format of the Mac, ignores these. Git refuses names like `.git` with them.
_IGNORED = dict.fromkeys(
    [*range(0x200C, 0x2010), *range(0x202A, 0x202F), *range(0x206A, 0x2070), 0xFEFF]
)


def drop_ignored(name: str) -> str:
    """Return *name* without the characters that some disks ignore."""
    return name.translate(_IGNORED)


def fold(text: str) -> str:
    """Return the same text for all names that a disk of this system can take for one.

    A Mac also takes a letter with an accent for the letter followed by the accent.
    """
    if not _IGNORES_CASE:
        return text
    return unicodedata.normalize("NFC", drop_ignored(text).casefold())
