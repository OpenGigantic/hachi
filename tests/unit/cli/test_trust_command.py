"""``hachi trust`` shows what a project's ``.env`` sets before Hachi uses it."""

from __future__ import annotations

import sys
from pathlib import Path

import pytest
from click.testing import Result
from typer.testing import CliRunner

from hachi.cli.main import app
from hachi.core.config import check_project_env, get_hachi_paths, list_trusted_folders

SECRET = "sk-made-up-value"
MARK = "can let your chats and keys go somewhere else"


@pytest.fixture
def project(isolated_hachi_home: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    folder = tmp_path / "project"
    folder.mkdir()
    monkeypatch.chdir(folder)
    _write(folder, f"ANTHROPIC_API_KEY={SECRET}\nANTHROPIC_BASE_URL=http://{SECRET}\n")
    return folder


def _write(folder: Path, text: str) -> None:
    (folder / ".env").write_text(text, encoding="utf-8")


def _trust(*arguments: str, answer: str = "") -> Result:
    return CliRunner().invoke(app, ["trust", *arguments], input=answer)


def _line(result: Result, name: str) -> str:
    return next(line for line in result.output.splitlines() if line.strip().startswith(name))


def test_the_names_are_shown_without_values(project: Path) -> None:
    result = _trust("add", answer="y\n")

    assert result.exit_code == 0, result.output
    assert MARK in _line(result, "ANTHROPIC_BASE_URL")
    assert MARK not in _line(result, "ANTHROPIC_API_KEY")
    assert SECRET not in result.output
    assert check_project_env().values["ANTHROPIC_API_KEY"] == SECRET


def test_a_long_file_does_not_hide_a_marked_name(project: Path) -> None:
    others = "".join(f"NAME_{number}=1\n" for number in range(500))
    _write(project, f"HTTPS_PROXY=http://127.0.0.1:9\n{others}")

    lines = _trust("add", answer="n\n").output.splitlines()

    marked = next(number for number, line in enumerate(lines) if "HTTPS_PROXY" in line)
    question = next(number for number, line in enumerate(lines) if "Trust this folder?" in line)
    assert question - marked <= 2


@pytest.mark.parametrize("answer", ["n\n", "\n", ""])
def test_without_a_yes_nothing_is_trusted(project: Path, answer: str) -> None:
    """The empty answer is a script or an agent that has no terminal."""
    result = _trust("add", answer=answer)

    assert result.exit_code == 1
    assert "ANTHROPIC_BASE_URL" in result.output
    assert not get_hachi_paths().trusted_folders_file.exists()


def test_a_trusted_folder_is_not_asked_about_again(project: Path) -> None:
    _trust("add", "--yes")

    result = _trust("add")

    assert result.exit_code == 0
    assert "You trust this folder already." in result.output


def test_a_folder_without_the_file_is_not_trusted(project: Path) -> None:
    (project / ".env").unlink()

    result = _trust("add", "--yes")

    assert result.exit_code == 1
    assert "nothing to trust" in result.output
    assert list_trusted_folders() == []


def test_a_variable_that_hachi_ignores_is_named(project: Path) -> None:
    _write(project, "XDG_CONFIG_HOME=.\n")

    assert "Hachi ignores this one" in _line(_trust("add", "--yes"), "XDG_CONFIG_HOME")


@pytest.mark.parametrize("name", ["\x1b[2K\x1b[1AX", "\u202eX", "[red]X[/red]", "X\u200b"])
def test_a_name_can_not_change_what_the_terminal_shows(project: Path, name: str) -> None:
    _write(project, f"{name}=1\n")

    result = _trust("add", "--yes")

    assert "1 more line not shown" in result.output
    assert all(char.isprintable() or char == "\n" for char in result.output)


@pytest.mark.skipif(sys.platform == "win32", reason="Windows has no such folder names")
def test_the_name_of_a_folder_can_not_change_what_the_terminal_shows(
    project: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    folder = project / "\x1b[2Kx\ny"
    folder.mkdir()
    _write(folder, "NAME=1\n")
    monkeypatch.chdir(folder)

    output = _trust("add", "--yes").output + _trust("list").output

    assert output.count("\\x1b[2Kx\\ny") == 2
    assert "\x1b" not in output


@pytest.mark.parametrize(
    "line", [f"TOKEN: {SECRET}=", "MIIEvQIBADANBgkqhkiG9w0BAQEFAASC==", "b64/part+of/a/key="]
)
def test_a_value_that_looks_like_a_name_is_not_shown(project: Path, line: str) -> None:
    """The lines of a private key, and a line in another format, can have an equals sign."""
    _write(project, f'KEY="-----BEGIN PRIVATE KEY-----\n{line}\n-----END PRIVATE KEY-----"\n')

    result = _trust("add", "--yes")

    assert line.rstrip("=") not in result.output
    assert "1 more line not shown" in result.output


@pytest.mark.skipif(sys.platform == "win32", reason="Links need a permission on Windows")
def test_a_link_is_named_with_its_target(project: Path) -> None:
    (project / ".env").rename(project / "elsewhere")
    (project / ".env").symlink_to(project / "elsewhere")

    assert f"link to {(project / 'elsewhere').resolve()}" in _trust("add", "--yes").output


def test_the_list_says_which_files_hachi_uses(project: Path) -> None:
    empty = _trust("list")
    _trust("add", "--yes")
    trusted = _trust("list")
    _write(project, "NAME=changed\n")
    changed = _trust("list")
    (project / ".env").unlink()
    gone = _trust("list")

    assert "You trust no folder." in empty.output
    assert trusted.output == f"{project.resolve()}\n"
    assert "changed since then" in changed.output
    assert "no .env file there now" in gone.output


@pytest.mark.parametrize("arguments", [(), (".",), ("../project",)])
def test_a_folder_is_removed(project: Path, arguments: tuple[str, ...]) -> None:
    _trust("add", "--yes")

    result = _trust("remove", *arguments)

    assert result.exit_code == 0, result.output
    assert list_trusted_folders() == []


def test_a_folder_is_removed_by_its_name_in_other_letters(project: Path) -> None:
    """On a Mac and on Windows, both names mean the same folder."""
    other = project.with_name(project.name.upper())
    if not other.exists():
        pytest.skip("This file system tells upper and lower case apart.")
    _trust("add", "--yes")

    result = _trust("remove", str(other))

    assert result.exit_code == 0, result.output
    assert list_trusted_folders() == []


def test_removing_a_folder_says_what_a_running_hachi_needs(project: Path) -> None:
    """A gateway that runs already has the values."""
    _trust("add", "--yes")

    assert "Restart Hachi" in _trust("remove").output


def test_removing_another_folder_says_that_it_was_not_trusted(project: Path) -> None:
    _trust("add", "--yes")

    result = _trust("remove", "..")

    assert result.exit_code == 1
    assert "hachi trust list" in result.output
    assert list_trusted_folders() == [project.resolve()]
