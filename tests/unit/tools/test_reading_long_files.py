"""How the agent reads a file that is longer than one tool result, or that isn't plain text."""

from __future__ import annotations

import json
import re
import sys
from collections.abc import Callable
from pathlib import Path
from types import SimpleNamespace

import pytest

from hachi.core.agent import ToolRegistry
from hachi.core.agent._loop import _compress_tool_output
from hachi.core.llm import ToolCall
from hachi.core.security import (
    InteractivePermissionGate,
    PermissionDecision,
    PermissionGate,
    generate_permissions_og,
)
from hachi.tools.file_tools import register_file_tools
from hachi.tools.os_tools import register_os_tools

_CONTENT = re.compile(
    r"<<<UNTRUSTED_CONTENT_BEGIN>>>\n(.*)\n<<<UNTRUSTED_CONTENT_END>>>(.*)\Z", re.DOTALL
)
_TEXT = "".join(f"line {number:04}\n" for number in range(2_000))

_Call = Callable[..., str]


@pytest.fixture
def folder(tmp_path: Path) -> Path:
    allowed = tmp_path / "allowed"
    allowed.mkdir()
    return allowed


@pytest.fixture
def call(tmp_path: Path, folder: Path, isolated_hachi_home: Path) -> _Call:
    """Call a file tool as the execution loop does, which cuts a long result."""
    rules = tmp_path / "device-permissions.og"
    rules.write_text(generate_permissions_og("guided", custom_paths=[str(folder)]), "utf-8")
    gate = InteractivePermissionGate(
        PermissionGate(rules), lambda _request: PermissionDecision(action="approve")
    )
    registry = ToolRegistry()
    register_os_tools(registry, gate)
    register_file_tools(registry, gate)

    def run(tool: str, **tool_input: object) -> str:
        return _compress_tool_output(
            str(registry.execute(ToolCall(id="1", name=tool, input=tool_input)))
        )

    return run


def _install_pdf_reader(monkeypatch: pytest.MonkeyPatch, *pages: str) -> None:
    read = [SimpleNamespace(extract_text=lambda text=text: text) for text in pages]
    reader = SimpleNamespace(PdfReader=lambda _data: SimpleNamespace(pages=read))
    monkeypatch.setitem(sys.modules, "pypdf", reader)


def _read_all(read_part: Callable[[int], str]) -> str:
    """Read a file to its end by following the offset that each part names."""
    text, offset = "", 0
    for _ in range(20):
        match = _CONTENT.search(read_part(offset))
        assert match is not None
        text += match[1]
        following = re.search(r"read on with offset (\d+)", match[2])
        if following is None:
            return text
        offset = int(following[1])
    raise AssertionError("the parts never end")


def test_read_file_reads_a_long_file_to_its_end(call: _Call, folder: Path) -> None:
    """BB-456: only the first 8,000 characters could be read."""
    path = folder / "long.txt"
    path.write_text(_TEXT, "utf-8", newline="")

    read = _read_all(lambda offset: call("read_file", path=str(path), offset=offset, limit=99_999))

    assert read == _TEXT


def test_a_part_says_where_it_is_and_how_much_is_left(call: _Call, folder: Path) -> None:
    """BB-456"""
    path = folder / "long.txt"
    path.write_text(_TEXT, "utf-8", newline="")

    middle = call("read_file", path=str(path), offset=100, limit=1_000)
    end = call("read_file", path=str(path), offset=19_990)

    assert "\nline 0010\nline 0011\n" in middle
    assert "\nline 0109\n\n" in middle
    assert middle.endswith(
        "\n[characters 100 to 1100 of 20000, 18900 left: read on with offset 1100]"
    )
    assert end.endswith("\n[characters 19990 to 20000 of 20000, 0 left]")


@pytest.mark.parametrize(
    ("offset", "limit", "content"),
    [(None, "1500", _TEXT[:1_500]), ("10", None, _TEXT[10:8_010]), (None, None, _TEXT[:8_000])],
)
def test_a_position_can_be_text_or_missing(
    call: _Call, folder: Path, offset: str | None, limit: str | None, content: str
) -> None:
    """BB-456: models send null for a value they leave out, and numbers as text."""
    path = folder / "long.txt"
    path.write_text(_TEXT, "utf-8", newline="")

    match = _CONTENT.search(call("read_file", path=str(path), offset=offset, limit=limit))

    assert match is not None
    assert match[1] == content


@pytest.mark.parametrize("limit", [1, 5, "20", 999])
def test_a_small_limit_means_lines_and_not_five_characters(
    call: _Call, folder: Path, limit: int | str
) -> None:
    """BB-888: for the first 5 lines, a model asked for limit 5, and read "item,"."""
    path = folder / "long.txt"
    path.write_text(_TEXT, "utf-8", newline="")

    match = _CONTENT.search(call("read_file", path=str(path), limit=limit))

    assert match is not None
    assert match[1] == _TEXT[:1_000]


def test_a_tool_result_that_was_cut_can_be_read_on(call: _Call, folder: Path) -> None:
    """BB-456: the offset counts the same characters as the note on a cut."""
    path = folder / "long.txt"
    path.write_text(_TEXT, "utf-8", newline="")

    first = _CONTENT.search(call("read_file", path=str(path)))
    assert first is not None
    assert first[2].endswith("[truncated: 20000 chars total, showing first 8000]")
    rest = _CONTENT.search(call("read_file", path=str(path), offset=8_000))
    assert rest is not None
    assert first[1] + rest[1] == _TEXT[:16_000]


def test_read_file_returns_the_text_of_a_pdf(
    call: _Call, folder: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """BB-456: a PDF gave an error about its encoding."""
    _install_pdf_reader(monkeypatch, "Invoice 42", "Total due 90 EUR")
    (folder / "invoice.pdf").write_bytes(b"%PDF-1.4\xff\xfe")

    result = call("read_file", path=str(folder / "invoice.pdf"))

    match = _CONTENT.search(result)
    assert match is not None
    assert match[1] == "Invoice 42\nTotal due 90 EUR"


@pytest.mark.parametrize("name", ["invoice.pdf", "minutes.docx"])
def test_read_file_says_what_a_document_needs(
    call: _Call, folder: Path, monkeypatch: pytest.MonkeyPatch, name: str
) -> None:
    """BB-456"""
    monkeypatch.setitem(sys.modules, "pypdf", None)
    monkeypatch.setitem(sys.modules, "docx", None)
    (folder / name).write_bytes(b"%PDF-1.4\xff\xfe")

    result = call("read_file", path=str(folder / name))

    assert result.startswith("Error reading file: Hachi can't read ")
    assert "files" in result
    assert "restart Hachi" in result


def test_read_attachment_reads_a_long_file_to_its_end(call: _Call, folder: Path) -> None:
    """BB-454: the rest of a long attachment was out of reach."""
    path = folder / "long.txt"
    path.write_text(_TEXT, "utf-8", newline="")
    file_id = json.loads(call("attach_file", path=str(path)))["file_id"]

    read = _read_all(
        lambda offset: call("read_attachment", file_id=file_id, offset=offset, limit=8_000)
    )

    assert read == _TEXT


def test_a_file_that_the_agent_attaches_can_be_read(call: _Call, folder: Path) -> None:
    """BB-457: the text was never extracted, and the agent was told to try again later."""
    path = folder / "notes.log"
    path.write_text("The meeting is at noon.", "utf-8")

    attached = json.loads(call("attach_file", path=str(path)))

    assert attached["status"] == "extracted"
    assert "The meeting is at noon." in call("read_attachment", file_id=attached["file_id"])


def test_the_agent_learns_why_an_attachment_has_no_text(call: _Call, folder: Path) -> None:
    """BB-457"""
    path = folder / "data.bin"
    path.write_bytes(b"\x00\x01\x02")

    attached = json.loads(call("attach_file", path=str(path)))

    assert "can't read this kind of file" in attached["problem"]
    assert json.loads(call("read_attachment", file_id=attached["file_id"])) == {
        "error": attached["problem"]
    }
