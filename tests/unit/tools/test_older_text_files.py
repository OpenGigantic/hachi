"""Text files that aren't UTF-8, such as notes that an older Windows program saved."""

from __future__ import annotations

import io
from pathlib import Path

import pytest

from hachi.core.agent import ToolRegistry
from hachi.core.llm import ToolCall
from hachi.core.security import PermissionGate, generate_permissions_og
from hachi.core.storage import UnreadableFileError, extract_text, read_lines
from hachi.tools.os_tools import register_os_tools

TEXT = "Müller café, 25 € pro Stück\nZweite Zeile"


def _read(folder: Path, name: str) -> str:
    rules = folder / "device-permissions.og"
    rules.write_text(generate_permissions_og("guided", custom_paths=[str(folder)]), "utf-8")
    registry = ToolRegistry()
    register_os_tools(registry, PermissionGate(rules))
    call = ToolCall(id="1", name="read_file", input={"path": str(folder / name)})
    return str(registry.execute(call))


@pytest.mark.parametrize("encoding", ["utf-8", "cp1252", "utf-16"])
def test_a_text_file_is_read_in_the_encoding_it_was_saved_in(tmp_path: Path, encoding: str) -> None:
    (tmp_path / "notes.txt").write_text(TEXT, encoding=encoding)

    assert TEXT in _read(tmp_path, "notes.txt")
    data = (tmp_path / "notes.txt").read_bytes()
    assert extract_text(io.BytesIO(data), "text/plain") == TEXT
    assert "".join(read_lines(io.BytesIO(data), "text/plain")) == TEXT


def test_a_file_that_holds_no_text_is_refused_with_a_reason(tmp_path: Path) -> None:
    (tmp_path / "song.bin").write_bytes(bytes(range(256)) * 40)

    assert "can't read this kind of file" in _read(tmp_path, "song.bin")
    with pytest.raises(UnreadableFileError):
        extract_text(io.BytesIO(bytes(range(256)) * 40), "application/octet-stream")


def test_an_empty_file_is_empty_and_not_an_error(tmp_path: Path) -> None:
    (tmp_path / "empty.txt").touch()

    assert "Error" not in _read(tmp_path, "empty.txt")
