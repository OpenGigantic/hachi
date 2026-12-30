#!/usr/bin/env python
"""Check docs/bug-bank.md for a number used twice and for an entry that lost a field.

Usage:
    uv run python scripts/check_bug_bank.py            # docs/bug-bank.md
    uv run python scripts/check_bug_bank.py PATH       # another file

Exit status is 0 when clean, 1 when there are findings, and 2 on a usage error.

`.gitattributes` sets `merge=union` on docs/bug-bank.md, so two pull requests that add an entry at
the same time both survive the merge and git reports no conflict (issue #991). A union merge can
also drop the last line of an entry without a word. This check names both. The duplicates that were
already on main when it was written are listed in KNOWN_DUPLICATES: they are reported but do not
fail the gate, so the check can block from the day it lands.
"""

from __future__ import annotations

import argparse
import re
import sys
from dataclasses import dataclass
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
BUG_BANK = ROOT / "docs" / "bug-bank.md"

# The five numbers that already occur twice on main when this check was written (issue #991).
KNOWN_DUPLICATES = frozenset({9, 10, 11, 24, 119})

# Entries up to this number predate the five-field template under "How to add an entry": many of
# them carry Symptom, Root cause, Avoid and Locked by and no Fix. They are left alone; an entry
# added after this check lands must hold all five fields.
LEGACY_MAX = 368

FIELDS = ("Symptom", "Root cause", "Fix", "Avoid", "Locked by")

_HEADING = re.compile(r"^### BB-(\d+):")
_FIELD = re.compile(r"^- (" + "|".join(FIELDS) + r"): ")


@dataclass(frozen=True)
class Entry:
    """One `### BB-N:` entry: its number, the line it starts on, and the fields it holds."""

    number: int
    line: int
    fields: tuple[str, ...]


def entries(text: str) -> list[Entry]:
    """Read every entry in the file, skipping fenced blocks such as the template."""
    found: list[Entry] = []
    in_fence = False
    start: tuple[int, int] | None = None
    fields: list[str] = []

    def close() -> None:
        nonlocal start, fields
        if start is not None:
            found.append(Entry(start[0], start[1], tuple(fields)))
        start = None
        fields = []

    for line_number, line in enumerate(text.splitlines(), start=1):
        if line.startswith("```"):
            in_fence = not in_fence
            continue
        if in_fence:
            continue
        heading = _HEADING.match(line)
        if heading:
            close()
            start = (int(heading.group(1)), line_number)
            continue
        if line.startswith("#"):
            close()
            continue
        if start is not None:
            field = _FIELD.match(line)
            if field:
                fields.append(field.group(1))
    close()
    return found


def check(path: Path) -> list[str]:
    """Return one finding per problem in the file at `path`."""
    items = entries(path.read_text(encoding="utf-8"))
    lines_by_number: dict[int, list[int]] = {}
    for entry in items:
        lines_by_number.setdefault(entry.number, []).append(entry.line)

    findings: list[str] = []
    for number, lines in sorted(lines_by_number.items()):
        if len(lines) < 2 or number in KNOWN_DUPLICATES:
            continue
        where = ", ".join(str(line) for line in lines)
        findings.append(f"BB-{number} is used {len(lines)} times, at lines {where}")

    for entry in items:
        if entry.number <= LEGACY_MAX:
            continue
        wrong = [field for field in FIELDS if entry.fields.count(field) != 1]
        if wrong:
            findings.append(
                f"BB-{entry.number} (line {entry.line}) must hold each field exactly once; "
                f"{', '.join(wrong)} is missing or repeated"
            )
    return findings


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Check the bug bank for duplicate numbers.")
    parser.add_argument("path", nargs="?", type=Path, default=BUG_BANK, help="file to check")
    args = parser.parse_args(argv)

    path: Path = args.path
    if not path.is_file():
        print(f"no such file: {path}", file=sys.stderr)
        return 2

    findings = check(path)
    for finding in findings:
        print(finding)
    if findings:
        print(f"{len(findings)} finding(s) in {path}", file=sys.stderr)
        return 1
    print(f"{path}: one entry per number, every field in place")
    return 0


if __name__ == "__main__":
    sys.exit(main())
