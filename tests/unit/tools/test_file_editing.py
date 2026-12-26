"""Changing a part of a file, without writing the rest of it again."""

from __future__ import annotations

from pathlib import Path

import pytest

from hachi.core.agent import ToolRegistry
from hachi.core.llm import ToolCall
from hachi.core.security import PermissionGate, generate_permissions_og
from hachi.core.storage import CheckpointManager
from hachi.tools.os_tools import register_os_tools

SETTINGS = "; edited by hand\n\n[server]\nport = 8080      ; the proxy expects this\n\n\n[log]\n"


class Desk:
    """A folder that Hachi may use, and its file tools."""

    def __init__(self, folder: Path, tier: str = "guided") -> None:
        self.folder = folder / "desk"
        self.folder.mkdir()
        rules = folder / "device-permissions.og"
        rules.write_text(generate_permissions_og(tier, custom_paths=[str(self.folder)]), "utf-8")
        self.registry = ToolRegistry()
        checkpoints = CheckpointManager(folder / "checkpoints")
        register_os_tools(self.registry, PermissionGate(rules), checkpoints)

    def call(self, tool: str, **arguments: object) -> str:
        return str(self.registry.execute(ToolCall(id="1", name=tool, input=arguments)))

    def edit(self, file: Path, old: object, new: object, **more: object) -> str:
        return self.call("edit_file", path=str(file), old_text=old, new_text=new, **more)

    def save(self, data: str | bytes, name: str = "notes.txt") -> Path:
        file = self.folder / name
        file.write_bytes(data.encode() if isinstance(data, str) else data)
        return file


REPEATED = "[server]\nport = 8080\ndebug = true\n\n[db]\ndebug = true\n"


@pytest.fixture
def desk(tmp_path: Path) -> Desk:
    return Desk(tmp_path)


def test_an_edit_leaves_the_rest_of_the_file_as_it_is(desk: Desk) -> None:
    file = desk.save(SETTINGS)

    answer = desk.edit(file, "port = 8080", "port = 9090")

    assert "Replaced 1 passage" in answer
    assert file.read_text("utf-8") == SETTINGS.replace("8080", "9090")


def test_a_file_longer_than_one_reading_can_be_edited(desk: Desk) -> None:
    text = "".join(f"Step {number}: wait.\n" for number in range(5_000))
    file = desk.save(text)

    desk.edit(file, "Step 4321: wait.", "Step 4321: go on.")

    assert file.read_text("utf-8") == text.replace("Step 4321: wait.", "Step 4321: go on.")


@pytest.mark.parametrize(
    ("before", "old", "new", "after"),
    [
        (b"one\r\ntwo\r\nthree\r\n", "one\ntwo", "1\n2", b"1\r\n2\r\nthree\r\n"),
        (b"one\r\ntwo\r\n", "two", "two\nthree", b"one\r\ntwo\r\nthree\r\n"),
        (b"one\r\ntwo\r\n", "one\r\ntwo", "1\r\n2", b"1\r\n2\r\n"),
        (b"a\nb\r\nc\nd\n", "c\nd", "e\nf", b"a\nb\r\ne\nf\n"),
        (b"a\nb\r\nc\nd\n", "b\nc", "e\nf", b"a\ne\r\nf\nd\n"),
        (b"a\nb\n", "a\r\nb", "c\r\nd", b"c\nd\n"),
        (b"\xef\xbb\xbfone\ntwo", "two", "2", b"\xef\xbb\xbfone\n2"),
    ],
    ids=["Windows", "a line", "written out", "mixed", "its other part", "Unix", "byte mark"],
)
def test_line_ends_stay_the_way_they_are(
    desk: Desk, before: bytes, old: str, new: str, after: bytes
) -> None:
    """read_file shows every line end as a line feed, so a model can't copy the others."""
    file = desk.save(before)

    desk.edit(file, old, new)

    assert file.read_bytes() == after


@pytest.mark.parametrize(
    ("old", "new", "reason"),
    [
        ("absent", "x", "isn't in"),
        ("twin", "x", "2 times"),
        ("", "x", "empty"),
        ("only", "only", "same"),
        ("only\n", "only\r\n", "same"),
        ("t.in", "x", "isn't in"),
    ],
)
def test_an_edit_that_does_not_fit_changes_nothing(
    desk: Desk, old: str, new: str, reason: str
) -> None:
    file = desk.save("twin\ntwin\nonly\n")

    answer = desk.edit(file, old, new)

    assert answer.startswith("Error")
    assert reason in answer
    assert file.read_text("utf-8") == "twin\ntwin\nonly\n"
    assert "Nothing to roll back" in desk.call("rollback_changes")


SPACED = "import a\n\n\ndef f():\n    return 1  \n\n\nf()\n \ng()\n"


@pytest.mark.parametrize(
    ("old", "expected"),
    [
        ("import a\n\ndef f():", "After its line 1, the file has 2 empty lines, and not 1."),
        ("import a\ndef f():", "After its line 1, the file has 2 empty lines, and not 0."),
        ("def f():\n\n    return 1", "After its line 1, the file has 0 empty lines, and not 1."),
        ("def f():\n    return 1\n\n\nf()", "Its line 2 ends with 2 spaces in the file."),
        ("\n\n\nimport a", "Leave out the empty lines at its beginning or end."),
        ("f()\n\ng()", "Below its line 1, the file has empty lines with spaces."),
    ],
)
def test_a_passage_with_other_empty_lines_is_explained(desk: Desk, old: str, expected: str) -> None:
    """BB-846: "copy it exactly" didn't help, and the model wrote the whole file again."""
    file = desk.save(SPACED)

    answer = desk.edit(file, old, "pass")

    assert answer.startswith("Error: old_text isn't in the file")
    assert expected in answer
    assert file.read_text("utf-8") == SPACED


@pytest.mark.parametrize("old", ["import b\n\ndef f():", "\n\n\n\n\n", "f()\nf()"])
def test_a_passage_with_other_words_is_not_explained(desk: Desk, old: str) -> None:
    answer = desk.edit(desk.save(SPACED), old, "pass")

    assert "copy the passage exactly" in answer


def test_the_advice_for_a_repeated_passage_keeps_the_lines_around_it(desk: Desk) -> None:
    """BB-819: the model added the lines around it to old_text only, and so deleted them."""
    file = desk.save(REPEATED)

    answer = desk.edit(file, "debug = true", "debug = false")

    assert "2 times" in answer
    assert "repeat it in new_text" in answer


def test_the_lines_added_to_find_the_place_are_not_deleted(desk: Desk) -> None:
    """BB-819: in 7 of 48 chats, sarvam-105b made old_text longer and forgot new_text."""
    file = desk.save(REPEATED)
    desk.edit(file, "debug = true", "debug = false")

    answer = desk.edit(file, "[server]\r\nport = 8080\r\ndebug = true", "debug = false")

    assert answer.startswith("Error")
    assert "would delete" in answer
    assert file.read_text("utf-8") == REPEATED

    around = "[server]\nport = 8080\n"
    desk.edit(file, f"{around}debug = true", f"{around}debug = false")

    assert file.read_text("utf-8") == REPEATED.replace("true", "false", 1)


def test_a_block_can_go_after_a_failed_try(desk: Desk) -> None:
    """BB-840: every deletion has the same new_text, so the refusal has to name the way."""
    file = desk.save("# Home\n- milk\n# Work\n- milk\n- pens\n")
    block = "# Work\n- milk\n- pens\n"
    desk.edit(file, "- milk\n", "")

    assert "replace_all" in desk.edit(file, block, "")
    desk.edit(file, block, "", replace_all=True)

    assert file.read_text("utf-8") == "# Home\n- milk\n"


def test_the_lines_can_go_after_another_edit(desk: Desk) -> None:
    """A later wish, such as "drop the server part", isn't the mistake of the edit before."""
    file = desk.save(REPEATED)
    desk.edit(file, "debug = true", "debug = false")
    desk.edit(file, "port = 8080\ndebug = true", "port = 8080\ndebug = false")

    desk.edit(file, "[db]\ndebug = true", "debug = false")

    assert file.read_text("utf-8") == "[server]\nport = 8080\ndebug = false\n\ndebug = false\n"


def test_another_file_can_lose_the_same_lines(desk: Desk) -> None:
    desk.edit(desk.save(REPEATED), "debug = true", "debug = false")
    other = desk.save(REPEATED, "other.ini")

    desk.edit(other, "[server]\nport = 8080\ndebug = true", "debug = false")

    assert other.read_text("utf-8") == "debug = false\n\n[db]\ndebug = true\n"


@pytest.mark.parametrize(
    ("old", "new", "expected"),
    [
        ("[server]\nport = 8080\ndebug = true", "debug = false", "2 lines shorter"),
        ("port = 8080\n", "", "1 line shorter"),
        ("[server]\nport = 8080", "[server]\nport = 9090", ""),
        ("port = 8080", "port = 9090\nhost = localhost", ""),
    ],
)
def test_an_edit_says_when_lines_are_gone(desk: Desk, old: str, new: str, expected: str) -> None:
    """BB-819: "Replaced 1 passage" hid that the lines around it were deleted."""
    answer = desk.edit(desk.save(REPEATED), old, new)

    assert "Replaced 1 passage" in answer
    assert expected in answer
    assert ("shorter" in answer) == bool(expected)


def test_lines_that_are_gone_are_counted_in_every_place(desk: Desk) -> None:
    file = desk.save("a\r\nend\r\na\r\nend\r\n")

    assert "2 lines shorter" in desk.edit(file, "a\nend", "a end", replace_all=True)


@pytest.mark.parametrize("everywhere", [True, "true"])
def test_every_place_is_changed_on_request(desk: Desk, everywhere: object) -> None:
    file = desk.save("add(1)\nadd(2)\n")

    answer = desk.edit(file, "add", "sum", replace_all=everywhere)

    assert "Replaced 2 passages" in answer
    assert file.read_text("utf-8") == "sum(1)\nsum(2)\n"


@pytest.mark.parametrize("everywhere", [False, "false", None])
def test_only_one_place_is_changed_otherwise(desk: Desk, everywhere: object) -> None:
    file = desk.save("add(1)\nadd(2)\n")

    assert "2 times" in desk.edit(file, "add", "sum", replace_all=everywhere)


def test_a_passage_with_different_line_ends_is_one_passage(desk: Desk) -> None:
    file = desk.save(b"a\r\nb\r\na\nb\n")

    assert "2 times" in desk.edit(file, "a\nb", "c\nd")
    desk.edit(file, "a\nb", r"\1\nd", replace_all=True)

    assert file.read_bytes() == rb"\1\nd" + b"\r\n" + rb"\1\nd" + b"\n"


def test_an_edit_can_be_undone(desk: Desk) -> None:
    file = desk.save(b"one\r\ntwo\r\n")
    desk.edit(file, "two", "2")
    assert file.read_bytes() == b"one\r\n2\r\n"

    desk.call("rollback_changes")

    assert file.read_bytes() == b"one\r\ntwo\r\n"


@pytest.mark.parametrize(
    "data", [bytes(range(256)), "Müller".encode("cp1252"), "text".encode("utf-16")]
)
def test_a_file_that_is_not_utf_8_text_is_left_alone(desk: Desk, data: bytes) -> None:
    file = desk.save(data)

    assert "isn't UTF-8 text" in desk.edit(file, "M", "N")
    assert file.read_bytes() == data


@pytest.mark.parametrize("tool", ["edit_file", "write_file"])
@pytest.mark.parametrize(
    ("name", "instead"),
    [("letter.docx", ".html"), ("Invoice.PDF", ".html"), ("budget.xlsx", ".csv"), ("a.png", "")],
)
def test_a_document_is_not_replaced_with_plain_text(
    desk: Desk, tool: str, name: str, instead: str
) -> None:
    """BB-791: the text became a file that Word can't open, and the old document was gone."""
    file = desk.save(b"PK\3\4 not text \xff", name)
    new = {"old_text": "a", "new_text": "b"} if tool == "edit_file" else {"content": "Dear Ann"}

    answer = desk.call(tool, path=str(file), **new)

    assert answer.startswith("Error")
    assert instead in answer
    assert "write_file can" not in answer
    assert file.read_bytes() == b"PK\3\4 not text \xff"
    assert "Nothing to roll back" in desk.call("rollback_changes")


def test_a_new_document_is_not_made_of_plain_text(desk: Desk) -> None:
    answer = desk.call("write_file", path=str(desk.folder / "letter.docx"), content="Dear Ann")

    assert ".html" in answer
    assert not (desk.folder / "letter.docx").exists()


@pytest.mark.parametrize(
    ("text", "old"), [("(0, 0, 0)", "0, 0"), ("====", "==="), ("a\na\na\n", "a\na\n")]
)
def test_places_that_overlap_count_as_more_than_one(desk: Desk, text: str, old: str) -> None:
    file = desk.save(text)

    assert "2 times" in desk.edit(file, old, "new")
    assert file.read_text("utf-8") == text


def test_a_passage_across_old_line_ends_is_found(desk: Desk) -> None:
    """read_file shows each of these line ends as a line feed."""
    file = desk.save(b"one\rtwo\rthree\r\r\nfour")

    desk.edit(file, "one\ntwo", "1\n2")
    desk.edit(file, "three\n\nfour", "3")

    assert file.read_bytes() == b"1\r2\r3"


@pytest.mark.parametrize(
    ("content", "old", "new", "expected"),
    [
        ("one\r\ntwo\r\nthree\r\n", "\ntwo\n", "\nTWO\n", "one\r\nTWO\r\nthree\r\n"),
        ("a\r\n\r\nb\r\n", "\n\nb", "\n\nc", "a\r\n\r\nc\r\n"),
        ("title\r\ntext\r\n", "title\n\ntext", "title\n\nTEXT", None),
        ("a" + "\r\n" * 60 + "c", "a" + "\n" * 60 + "b", "x", None),
    ],
    ids=["starts with one", "starts with two", "one is not two", "many without a match"],
)
def test_a_windows_line_end_is_one_line_end(
    desk: Desk, content: str, old: str, new: str, expected: str | None
) -> None:
    """BB-795: it also matched two line ends, and trying every way took forever."""
    file = desk.save(content)

    answer = desk.edit(file, old, new)

    assert file.read_bytes().decode() == (expected or content)
    assert ("isn't in the file" in answer) == (expected is None)


def test_an_empty_line_of_a_windows_file_can_go(desk: Desk) -> None:
    file = desk.save("a\r\nb\r\n\r\nc\r\n")

    desk.edit(file, "\n\n", "", replace_all=True)

    assert file.read_bytes() == b"a\r\nbc\r\n"


@pytest.mark.parametrize(
    ("content", "lines"),
    [("a\nb\n", "2 lines"), ("a\nb", "2 lines"), ("a", "1 line"), ("", "0 lines")],
)
def test_the_answer_counts_the_lines(desk: Desk, content: str, lines: str) -> None:
    """BB-793: sarvam-105b wrote 69 rows, and told the user that there were 38."""
    answer = desk.call("write_file", path=str(desk.folder / "rows.txt"), content=content)

    assert f"Successfully wrote {len(content)} characters in {lines} to" in answer


def test_a_missing_file_and_a_folder_are_named(desk: Desk) -> None:
    assert "does not exist" in desk.edit(desk.folder / "absent.txt", "a", "b")
    assert "not a regular file" in desk.edit(desk.folder, "a", "b")
    assert not (desk.folder / "absent.txt").exists()


def test_an_edit_needs_the_permission_to_write(tmp_path: Path) -> None:
    desk = Desk(tmp_path)
    outside = tmp_path / "outside.txt"
    outside.write_text("text", "utf-8")

    assert "Permission Denied" in desk.edit(outside, "text", "other")
    # The answer must not tell whether the passage is in a file that Hachi may not open.
    assert desk.edit(outside, "text", "other") == desk.edit(outside, "absent", "other")
    assert outside.read_text("utf-8") == "text"


def test_the_read_only_tier_refuses_an_edit(tmp_path: Path) -> None:
    desk = Desk(tmp_path, "sandbox")
    file = desk.save("text")

    assert "Permission Denied" in desk.edit(file, "text", "other")
    assert file.read_text("utf-8") == "text"


def test_an_edit_can_not_make_a_file_larger_than_allowed(tmp_path: Path) -> None:
    desk = Desk(tmp_path)
    gate = PermissionGate(tmp_path / "device-permissions.og")
    file = desk.save("small")

    answer = desk.edit(file, "small", "x" * (gate.max_file_size_bytes + 1))

    assert "max_file_size_mb" in answer
    assert file.read_text("utf-8") == "small"
