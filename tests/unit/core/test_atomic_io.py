"""Files are written or deleted as a whole, or not at all."""

from __future__ import annotations

import hashlib
import os
import stat
from pathlib import Path

import pytest

from hachi.core.storage import (
    ChecksumError,
    atomic_write_chunks,
    atomic_write_document,
    atomic_write_text,
    deleting,
)


def test_writes_the_chunks_when_the_hash_matches(tmp_path: Path) -> None:
    target = tmp_path / "models" / "model.bin"
    atomic_write_chunks(target, [b"abc", b"def"], sha256=hashlib.sha256(b"abcdef").hexdigest())
    assert target.read_bytes() == b"abcdef"


def test_a_wrong_hash_leaves_the_old_file_and_no_temp_file(tmp_path: Path) -> None:
    target = tmp_path / "model.bin"
    target.write_bytes(b"old")
    with pytest.raises(ChecksumError):
        atomic_write_chunks(target, [b"new"], sha256=hashlib.sha256(b"other").hexdigest())
    assert target.read_bytes() == b"old"
    assert [p.name for p in tmp_path.iterdir()] == ["model.bin"]


@pytest.mark.skipif(os.name == "nt", reason="Windows has no file modes.")
@pytest.mark.parametrize("mode", [0o600, 0o640])
def test_a_text_gets_the_mode_that_was_asked_for(tmp_path: Path, mode: int) -> None:
    target = tmp_path / "rules.og"
    atomic_write_text(target, "a", mode=mode)
    assert stat.S_IMODE(target.stat().st_mode) == mode


def test_a_file_is_gone_after_the_change_it_belongs_to(tmp_path: Path) -> None:
    target = tmp_path / "server.og"
    target.write_text("a", encoding="utf-8")
    with deleting(target) as was_there:
        assert was_there
    with deleting(target) as was_there:
        assert not was_there
    assert list(tmp_path.iterdir()) == []


def test_a_file_comes_back_when_the_change_fails(tmp_path: Path) -> None:
    target = tmp_path / "server.og"
    target.write_text("a", encoding="utf-8")
    with pytest.raises(ValueError, match="refused"), deleting(target):
        raise ValueError("refused")
    assert [(p.name, p.read_text(encoding="utf-8")) for p in tmp_path.iterdir()] == [
        ("server.og", "a")
    ]


def test_a_document_is_replaced_as_a_whole(tmp_path: Path) -> None:
    target = tmp_path / "new" / "letter.docx"

    atomic_write_document(target, b"one")
    atomic_write_document(target, b"two")

    assert target.read_bytes() == b"two"
    assert [p.name for p in target.parent.iterdir()] == ["letter.docx"]


@pytest.mark.skipif(os.name == "nt", reason="Windows has no file modes.")
def test_a_document_has_the_mode_of_a_plain_write_or_of_the_old_file(tmp_path: Path) -> None:
    plain, new, old = tmp_path / "plain", tmp_path / "new.docx", tmp_path / "old.docx"
    plain.write_bytes(b"x")
    old.write_bytes(b"x")
    old.chmod(0o640)

    atomic_write_document(new, b"y")
    atomic_write_document(old, b"y")

    assert stat.S_IMODE(new.stat().st_mode) == stat.S_IMODE(plain.stat().st_mode)
    assert stat.S_IMODE(old.stat().st_mode) == 0o640


@pytest.mark.skipif(os.name == "nt" or os.geteuid() == 0, reason="Modes don't close a file here.")
def test_a_write_protected_document_is_left_alone(tmp_path: Path) -> None:
    target = tmp_path / "letter.docx"
    target.write_bytes(b"old")
    target.chmod(0o400)

    with pytest.raises(PermissionError):
        atomic_write_document(target, b"new")

    assert target.read_bytes() == b"old"
    assert [p.name for p in tmp_path.iterdir()] == ["letter.docx"]


def test_a_document_that_can_not_take_its_place_leaves_no_temp_file(tmp_path: Path) -> None:
    folder = tmp_path / "letter.docx"
    (folder / "inside").mkdir(parents=True)

    with pytest.raises(OSError, match=r"letter\.docx"):
        atomic_write_document(folder, b"new")

    assert [p.name for p in tmp_path.iterdir()] == ["letter.docx"]
