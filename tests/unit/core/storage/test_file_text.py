"""What Hachi reads out of a file, and what it says about one that it can't read."""

from __future__ import annotations

import io
import sqlite3
import sys
from contextlib import closing
from pathlib import Path
from types import SimpleNamespace

import pytest

from hachi.core.storage import (
    DamagedFileError,
    FileMetaStore,
    UnreadableFileError,
    describe_readable_files,
    extract_text,
    resolve_media_type,
)

_WORD = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
_OLD_OFFICE = bytes.fromhex("D0CF11E0A1B11AE1") + b"\x00" * 32


@pytest.mark.parametrize(
    ("name", "claimed", "expected"),
    [
        ("app.ts", "video/mp2t", "text/x-typescript"),
        ("SERVER.LOG", "application/octet-stream", "text/plain"),
        ("lease.pdf", "text/plain", "application/pdf"),
        ("notes", "Text/Plain; charset=utf-8", "text/plain"),
        ("drawing.xyz", "image/x-xyz", "image/x-xyz"),
        ("pdf", "", "application/octet-stream"),
    ],
)
def test_the_name_decides_the_type(name: str, claimed: str, expected: str) -> None:
    """BB-453"""
    assert resolve_media_type(name, claimed) == expected


@pytest.mark.parametrize(
    ("data", "text"),
    [
        (b"select 1;", "select 1;"),
        ("Grüße, 日本語".encode(), "Grüße, 日本語"),
        ("PowerShell writes this".encode("utf-16"), "PowerShell writes this"),
        (b"caf\xe9", "caf\ufffd"),
    ],
    ids=["ASCII", "UTF-8", "UTF-16", "Latin-1"],
)
def test_a_file_of_an_unknown_type_is_read_if_it_holds_text(data: bytes, text: str) -> None:
    """BB-453"""
    assert extract_text(io.BytesIO(data), "application/octet-stream") == text


@pytest.mark.parametrize(
    ("data", "media_type", "reason"),
    [
        (b"", "text/plain", "is empty"),
        (b" \n\n", "text/plain", "has no text"),
        (b"\x7fELF\x00\x00", "application/octet-stream", "can't read this kind of file"),
        (bytes(range(128, 256)), "application/octet-stream", "can't read this kind of file"),
        (_OLD_OFFICE, "application/msword", "in an old format or has a password"),
        (_OLD_OFFICE, _WORD, "in an old format or has a password"),
    ],
)
def test_a_file_without_readable_text_says_why(data: bytes, media_type: str, reason: str) -> None:
    """BB-453"""
    with pytest.raises(UnreadableFileError, match=reason):
        extract_text(io.BytesIO(data), media_type)


def test_a_pdf_with_a_password_says_so(monkeypatch: pytest.MonkeyPatch) -> None:
    """BB-453"""

    class FileNotDecryptedError(Exception):
        """Named like the error that pypdf raises."""

    def refuse(_data: object) -> None:
        raise FileNotDecryptedError("File has not been decrypted")

    monkeypatch.setitem(sys.modules, "pypdf", SimpleNamespace(PdfReader=refuse))

    with pytest.raises(DamagedFileError, match="has a password"):
        extract_text(io.BytesIO(b"%PDF-1.4"), "application/pdf")


def test_the_readable_kinds_are_listed_with_the_command_for_the_others(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """BB-453: nothing said that PDF and Word files need an extra."""
    monkeypatch.setitem(sys.modules, "pypdf", SimpleNamespace(PdfReader=None))
    monkeypatch.setitem(sys.modules, "docx", None)
    monkeypatch.setitem(sys.modules, "openpyxl", None)

    listed = describe_readable_files()

    assert listed.startswith("text, PDF; for Word, Excel run: ")


def test_the_file_list_of_an_older_version_gains_the_reason(tmp_path: Path) -> None:
    """BB-453: files.db from before the reason was stored still opens."""
    path = tmp_path / "files.db"
    with closing(sqlite3.connect(path)) as conn, conn:
        conn.execute(
            "CREATE TABLE files (file_id TEXT PRIMARY KEY, name TEXT NOT NULL, media_type TEXT "
            "NOT NULL, size INTEGER NOT NULL, status TEXT NOT NULL DEFAULT 'stored', "
            "created_at TEXT NOT NULL, extracted_text_ref TEXT)"
        )
        conn.execute(
            "INSERT INTO files VALUES ('f1', 'a.pdf', 'application/pdf', 3, 'stored', "
            "'2026-12-01T00:00:00+00:00', NULL)"
        )

    store = FileMetaStore(path)
    before = store.get("f1")
    store.update_status("f1", "stored", problem="This file is empty.")
    after = store.get("f1")

    assert before is not None
    assert before.problem is None
    assert after is not None
    assert after.problem == "This file is empty."
