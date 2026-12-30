"""A write that fails must leave the file as it was (issue #1024).

``write_file`` and ``edit_file`` used to open the file itself and write into it, so a full
disk or a size limit left the old text replaced by the first part of the new text, with the
tool only saying "Error writing file". The file is now written beside and swapped in, or,
for a file with several names, written in place and put back on failure.
"""

from __future__ import annotations

import contextlib
import signal
import stat
import sys
from collections.abc import Iterator
from pathlib import Path

import pytest

from hachi.core.storage._atomic_io import DamagedFileError
from hachi.tools.os_tools import _make_edit_file, _raw_write_file

if sys.platform == "win32":
    pytest.skip("RLIMIT_FSIZE is not available on Windows", allow_module_level=True)

import resource

OLD_TEXT = "".join(f"old line {index}\n" for index in range(1000))  # ~12,000 bytes
MARKER = "old line 999"


@contextlib.contextmanager
def file_size_limit(limit: int) -> Iterator[None]:
    """Make every write past *limit* bytes fail, the way a full disk does.

    ``RLIMIT_FSIZE`` raises ``SIGXFSZ`` unless the signal is ignored, so ignore it for the
    duration and let the write return ``EFBIG`` instead.
    """
    previous_handler = signal.signal(signal.SIGXFSZ, signal.SIG_IGN)
    soft, hard = resource.getrlimit(resource.RLIMIT_FSIZE)
    resource.setrlimit(resource.RLIMIT_FSIZE, (limit, hard))
    try:
        yield
    finally:
        resource.setrlimit(resource.RLIMIT_FSIZE, (soft, hard))
        signal.signal(signal.SIGXFSZ, previous_handler)


def test_write_file_that_hits_the_size_limit_leaves_the_old_text(tmp_path: Path) -> None:
    target = tmp_path / "notes.txt"
    target.write_text(OLD_TEXT, encoding="utf-8")

    with file_size_limit(20_000):
        answer = _raw_write_file(str(target), "x" * 90_000)

    assert answer.startswith("Error writing file:")
    assert "left as it was" in answer
    assert target.read_text(encoding="utf-8") == OLD_TEXT
    assert [path.name for path in tmp_path.iterdir()] == ["notes.txt"], "temp file left behind"


def test_edit_file_that_hits_the_size_limit_leaves_the_old_text(tmp_path: Path) -> None:
    target = tmp_path / "notes.txt"
    target.write_text(OLD_TEXT, encoding="utf-8")
    edit_file = _make_edit_file(None, None)

    with file_size_limit(20_000):
        answer = edit_file(str(target), MARKER, "y" * 90_000)

    assert answer.startswith("Error editing file:")
    assert target.read_text(encoding="utf-8") == OLD_TEXT


def test_a_hard_linked_file_keeps_both_names_on_a_failed_write(tmp_path: Path) -> None:
    target = tmp_path / "notes.txt"
    target.write_text(OLD_TEXT, encoding="utf-8")
    other_name = tmp_path / "also-notes.txt"
    other_name.hardlink_to(target)

    with file_size_limit(20_000):
        answer = _raw_write_file(str(target), "z" * 90_000)

    assert answer.startswith("Error writing file:")
    assert target.read_text(encoding="utf-8") == OLD_TEXT
    assert other_name.read_text(encoding="utf-8") == OLD_TEXT


def test_edit_file_reports_text_it_could_not_put_back(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    target = tmp_path / "notes.txt"
    target.write_text(OLD_TEXT, encoding="utf-8")
    edit_file = _make_edit_file(None, None)

    def damaged(path: Path, data: bytes, *, mode: int | None = None) -> None:
        raise DamagedFileError("disk full, and the old text could not be put back")

    monkeypatch.setattr("hachi.tools.os_tools.atomic_write_document", damaged)

    answer = edit_file(str(target), MARKER, "new line\n")

    assert answer.startswith("Error editing file:")
    assert "old text could not be put back" in answer
    assert target.read_text(encoding="utf-8") == OLD_TEXT


def test_a_write_that_succeeds_keeps_the_file_mode_and_its_other_name(tmp_path: Path) -> None:
    target = tmp_path / "notes.txt"
    target.write_text(OLD_TEXT, encoding="utf-8")
    target.chmod(0o640)
    other_name = tmp_path / "also-notes.txt"
    other_name.hardlink_to(target)

    answer = _raw_write_file(str(target), "new text\n")

    assert answer.startswith("Successfully wrote")
    assert target.read_text(encoding="utf-8") == "new text\n"
    assert other_name.read_text(encoding="utf-8") == "new text\n", "the hard link was broken"
    assert stat.S_IMODE(target.stat().st_mode) == 0o640
