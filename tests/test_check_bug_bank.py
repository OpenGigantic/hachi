"""Tests for scripts/check_bug_bank.py, the bug-bank number and field check (issue #991)."""

from __future__ import annotations

from pathlib import Path

from scripts import check_bug_bank as cb

GOOD = """# Bug bank

## Entries

### BB-400: something broke

- Symptom: it broke.
- Root cause: the cause.
- Fix: the fix.
- Avoid: do not do it.
- Locked by: a test.
"""


def _findings(tmp_path: Path, text: str) -> list[str]:
    path = tmp_path / "bug-bank.md"
    path.write_text(text, encoding="utf-8")
    return cb.check(path)


def test_a_well_formed_entry_passes(tmp_path: Path) -> None:
    assert _findings(tmp_path, GOOD) == []


def test_a_number_used_twice_is_named(tmp_path: Path) -> None:
    findings = _findings(tmp_path, GOOD + GOOD)
    assert any("BB-400 is used 2 times" in finding for finding in findings)


def test_a_known_duplicate_does_not_fail(tmp_path: Path) -> None:
    text = GOOD.replace("BB-400", "BB-9") * 2
    assert _findings(tmp_path, text) == []


def test_an_entry_missing_a_field_is_named(tmp_path: Path) -> None:
    findings = _findings(tmp_path, GOOD.replace("- Locked by: a test.\n", ""))
    assert any("BB-400" in finding and "Locked by" in finding for finding in findings)


def test_a_field_written_twice_is_named(tmp_path: Path) -> None:
    findings = _findings(tmp_path, GOOD + "- Fix: again.\n")
    assert any("Fix" in finding for finding in findings)


def test_the_template_inside_a_fence_is_ignored(tmp_path: Path) -> None:
    template = "```markdown\n### BB-N: a title\n\n- Symptom: x.\n- Avoid: y.\n```\n\n"
    assert _findings(tmp_path, GOOD.replace("## Entries", template + "## Entries")) == []


def test_a_legacy_entry_keeps_its_four_fields(tmp_path: Path) -> None:
    legacy = GOOD.replace("BB-400", "BB-2").replace("- Fix: the fix.\n", "")
    assert _findings(tmp_path, legacy) == []


def test_main_reports_a_missing_file(tmp_path: Path) -> None:
    assert cb.main([str(tmp_path / "nope.md")]) == 2
