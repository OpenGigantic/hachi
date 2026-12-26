"""The spellings, file types, and patterns that people and models use in a search."""

from __future__ import annotations

import re
from pathlib import Path

import pytest

from hachi.core.agent import ToolRegistry
from hachi.core.llm import ToolCall
from hachi.core.security import PermissionGate, generate_permissions_og
from hachi.tools import file_search
from hachi.tools.file_search import register_file_search
from hachi.tools.os_tools import register_os_tools


@pytest.fixture
def notes(tmp_path: Path) -> Path:
    folder = tmp_path / "Notes"
    (folder / "keys").mkdir(parents=True)
    return folder


def _call(notes: Path, tool: str = "find_files", **arguments: str) -> str:
    text = generate_permissions_og("guided", custom_paths=[str(notes)])
    text = re.sub(r"(?m)^blocked_paths=.*$", f"blocked_paths={notes / 'keys'}", text)
    rules = notes.parent / "device-permissions.og"
    rules.write_text(text, encoding="utf-8")
    registry = ToolRegistry()
    register_file_search(registry, PermissionGate(rules))
    register_os_tools(registry, PermissionGate(rules))
    return str(registry.execute(ToolCall(id="1", name=tool, input=arguments)))


@pytest.mark.parametrize("before", [65_533, 65_536, 131_069])
def test_a_word_is_found_wherever_it_is_in_a_long_line(notes: Path, before: int) -> None:
    (notes / "export.json").write_text("x" * before + "Lisbon" + "y" * 90_000, encoding="utf-8")

    assert "Found 1 file " in _call(notes, words="lisbon")


@pytest.mark.parametrize(
    ("name", "content", "words"),
    [
        ("a.rtf", rb"{\rtf1\ansi \f0 M\'fcller owes 40}", "müller"),
        ("a.rtf", rb"{\rtf1\ansi \uc0\u8364 40 for caf\u233 }", "café"),
        ("a.rtf", rb"{\rtf1\ansi the \b dent\b0 ist}", "dentist"),
        ("a.rtf", rb"{\rtf1\ansi\uc1 it\u8217\'92s caf\u233\'e9}", "it's café"),
        # As a Mac writes it: `\uc0` once, and a space after each number.
        ("a.rtf", rb"{\rtf1\ansi \uc0\u8364 5 \u8594 \'e9t\'e9}", "→été"),
        ("a.rtf", rb"{\rtf1\ansi\ansicpg1251 \u1087\'ef\u1083\'eb\u1072\'e0\u1085\'ed}", "план"),
        ("a.html", b"<p>M&uuml;ller &amp; S&#246;hne</p>", "müller söhne"),
        ("a.txt", "den\u00adtist".encode(), "dentist"),
        ("a.txt", "I don\u2019t know".encode(), "don't"),
        ("a.txt", b"the dentist called", '"dentist called"'),
        ("a.txt", b"the dentist called", "\u201cdentist\u201d"),
    ],
)
def test_a_word_is_found_in_the_way_a_program_saved_it(
    notes: Path, name: str, content: bytes, words: str
) -> None:
    (notes / name).write_bytes(content)

    assert "Found 1 file " in _call(notes, words=words)


@pytest.mark.parametrize(
    ("pattern", "count"),
    [
        ("*.jpg, *.png", 2),
        ("*.jpg,*.png", 2),
        (".jpg, .png", 2),
        ("*.{jpg,png}", 2),
        ("**/*.jpg", 1),
        ("./*.png", 1),
        ("Smith, John", 1),
        ('"Smith, John.pdf"', 1),
    ],
)
def test_the_patterns_that_models_write_work(notes: Path, pattern: str, count: int) -> None:
    for name in ("a.jpg", "b.png", "Smith, John.pdf"):
        (notes / name).write_text("x", encoding="utf-8")

    assert f"Found {count} file" in _call(notes, name=pattern)


def test_a_name_with_a_folder_in_it_says_what_to_do(notes: Path) -> None:
    answer = _call(notes, name="Taxes/2024.pdf")

    assert answer.startswith("Error")
    assert "folder" in answer


def test_a_folder_is_found_by_its_name(notes: Path) -> None:
    (notes / "Taxes 2024").mkdir()
    (notes / "Taxes 2024" / "bill.txt").write_text("x", encoding="utf-8")
    (notes / "keys" / "taxes").mkdir()

    for arguments in ({"name": "taxes"}, {"words": "taxes 2024"}):
        answer = _call(notes, **arguments)
        assert "Found 1 folder" in answer
        assert f"{notes / 'Taxes 2024'} (folder" in answer
        assert "keys" not in answer


def test_the_answer_says_which_kinds_and_folders_were_left_out(notes: Path) -> None:
    (notes / "talk.pptx").write_bytes(b"PK\0\1\2\xff\xfe\xfd")
    (notes / "photo.heic").write_bytes(b"\0\1\2\xff\xfe\xfd")
    (notes / "app" / "node_modules" / "x").mkdir(parents=True)

    answer = _call(notes, words="dentist")

    assert "Hachi can't read .pptx files" in answer
    assert "no text, like pictures" in answer
    assert "node_modules" in answer


def test_a_file_with_every_word_counts_even_when_the_time_is_up(
    notes: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (notes / "a.txt").write_text("dentist\n" * 5, encoding="utf-8")
    real = file_search._shorten
    now = [0.0]
    monkeypatch.setattr(file_search, "monotonic", lambda: now[0])

    def _slowly(line: str, words: list[str]) -> str:
        now[0] += 1_000
        return real(line, words)

    monkeypatch.setattr(file_search, "_shorten", _slowly)

    answer = _call(notes, words="dentist")

    assert "Found 1 file " in answer
    assert "the time was up" in answer


def test_a_closed_file_is_not_named(notes: Path) -> None:
    (notes / "keys" / "pin.txt").write_text("1234", encoding="utf-8")

    assert "pin.txt" not in _call(notes, name="pin")
    assert "pin.txt" not in _call(notes, words="1234")


@pytest.mark.parametrize("content", ["Grüße".encode("cp1252"), "Grüße".encode("utf-16")])
def test_a_changed_encoding_is_mentioned(notes: Path, content: bytes) -> None:
    letter = notes / "letter.txt"
    letter.write_bytes(content)

    assert "UTF-8" in _call(notes, "write_file", path=str(letter), content="Grüße, Eva")
    assert "UTF-8" not in _call(notes, "write_file", path=str(letter), content="Grüße, Eva!")
