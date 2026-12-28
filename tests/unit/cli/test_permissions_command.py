"""`hachi permissions` does everything it was asked to, or says why it did nothing."""

from __future__ import annotations

from pathlib import Path

import pytest
from click.testing import Result
from typer.testing import CliRunner

from hachi.cli.main import app
from hachi.core.config import get_hachi_paths, save_permission_tier
from hachi.core.security import PermissionGate

pytestmark = pytest.mark.usefixtures("isolated_hachi_home")


def _permissions(*options: str, answers: str = "") -> Result:
    return CliRunner().invoke(app, ["permissions", *options], input=answers)


def _gate() -> PermissionGate:
    return PermissionGate(get_hachi_paths().permissions_file)


def _reads(folder: Path) -> bool:
    return bool(_gate().check_path(str(folder / "a.txt"), "read").allowed)


@pytest.fixture
def work(tmp_path: Path) -> Path:
    return tmp_path / "work"


@pytest.fixture
def private(work: Path) -> Path:
    """A folder inside *work*, so only a block keeps Hachi out of it."""
    return work / "private"


def test_every_option_is_applied(work: Path, private: Path) -> None:
    """BB-606: --allow with --block saved only the first, and said nothing of the other."""
    save_permission_tier("sandbox")

    result = _permissions("--tier", "guided", "--allow", str(work), "--block", str(private))

    assert result.exit_code == 0, result.output
    assert _gate().tier == "guided"
    assert _reads(work)
    assert not _reads(private)


def test_a_wrong_tier_changes_nothing(work: Path) -> None:
    save_permission_tier("guided")
    before = get_hachi_paths().permissions_file.read_bytes()

    result = _permissions("--tier", "bogus", "--allow", str(work))

    assert result.exit_code == 1
    assert get_hachi_paths().permissions_file.read_bytes() == before


def test_a_reset_with_another_option_is_refused(work: Path) -> None:
    save_permission_tier("guided")
    before = get_hachi_paths().permissions_file.read_bytes()

    result = _permissions("--reset", "--allow", str(work), answers="1\n")

    assert result.exit_code == 2
    assert "--reset" in result.output
    assert get_hachi_paths().permissions_file.read_bytes() == before


def test_a_reset_that_was_stopped_changes_nothing(work: Path) -> None:
    """BB-606: --reset deleted the blocked folders before the first question."""
    save_permission_tier("unrestricted")
    _permissions("--block", str(work))

    stopped = _permissions("--reset", answers="")

    assert stopped.exit_code == 1
    assert _gate().tier == "unrestricted"
    assert not _reads(work)


def test_a_reset_that_cannot_be_saved_keeps_the_rules(work: Path) -> None:
    """BB-606: the old rules were gone when settings.toml refused the new tier."""
    save_permission_tier("unrestricted")
    _permissions("--block", str(work))
    before = get_hachi_paths().permissions_file.read_bytes()
    get_hachi_paths().global_config_toml.write_text("[agent\n", encoding="utf-8")

    result = _permissions("--reset", answers="1\n")

    assert isinstance(result.exception, SystemExit)
    assert result.exit_code == 1
    assert "settings.toml" in "".join(result.output.split())
    assert get_hachi_paths().permissions_file.read_bytes() == before


def test_a_finished_reset_starts_from_scratch(work: Path) -> None:
    save_permission_tier("unrestricted")
    _permissions("--block", str(work))

    result = _permissions("--reset", answers="3\n")

    assert result.exit_code == 0, result.output
    assert _reads(work)


@pytest.mark.parametrize("option", ["--allow", "--block"])
def test_a_folder_that_was_not_saved_is_a_failure(work: Path, option: str) -> None:
    """BB-606: a script that blocked a folder got exit status 0, and nothing was blocked."""
    get_hachi_paths().permissions_file.unlink(missing_ok=True)

    result = _permissions(option, str(work))

    assert result.exit_code == 1
    assert "hachi permissions --reset" in " ".join(result.output.split())


@pytest.mark.parametrize("option", ["--allow", "--block"])
def test_a_folder_with_a_comma_is_refused(tmp_path: Path, option: str) -> None:
    """BB-648: the file reads it as two folders, so the folder itself wasn't blocked."""
    save_permission_tier("guided")
    before = get_hachi_paths().permissions_file.read_bytes()

    result = _permissions(option, str(tmp_path / "Taxes, 2026"))

    assert result.exit_code == 1
    assert "comma" in result.output
    assert get_hachi_paths().permissions_file.read_bytes() == before


def test_a_folder_does_not_replace_access_to_all_of_them(work: Path, tmp_path: Path) -> None:
    """BB-648: allowing one more folder closed all the others."""
    save_permission_tier("unrestricted")

    result = _permissions("--allow", str(work))

    assert result.exit_code == 0, result.output
    assert _reads(work)
    assert _reads(tmp_path / "another")


@pytest.mark.parametrize("option", ["--allow", "--block"])
@pytest.mark.parametrize("name", ["trail ", "trail\t", "trail\u2028more", "trail\nmore"])
def test_a_name_that_the_file_does_not_give_back_is_refused(
    tmp_path: Path, option: str, name: str
) -> None:
    """BB-662: --block said that it worked, blocked the sibling, and left the folder open."""
    save_permission_tier("guided")
    before = get_hachi_paths().permissions_file.read_bytes()

    result = _permissions(option, str(tmp_path / name))

    assert result.exit_code == 1
    assert "would read it as" in result.output
    assert get_hachi_paths().permissions_file.read_bytes() == before


@pytest.mark.parametrize("name", ["my trail", "café", "a=b", "[red]", "::end", "#1"])
def test_a_name_that_the_file_gives_back_is_blocked(tmp_path: Path, name: str) -> None:
    save_permission_tier("unrestricted")

    result = _permissions("--block", str(tmp_path / name))

    assert result.exit_code == 0, result.output
    assert not _reads(tmp_path / name)
    assert _reads(tmp_path / "another")


def test_a_refused_folder_leaves_the_tier_alone(tmp_path: Path) -> None:
    """BB-662: the tier changed before the command failed."""
    save_permission_tier("guided")

    result = _permissions("--tier", "unrestricted", "--block", str(tmp_path / "trail "))

    assert result.exit_code == 1
    assert _gate().tier == "guided"


@pytest.mark.parametrize("option", ["--allow", "--block"])
def test_a_folder_goes_into_the_section_that_the_gate_reads(
    work: Path, private: Path, option: str
) -> None:
    """BB-767: it said "Added", and the folder went into the first line with that name."""
    file = get_hachi_paths().permissions_file
    file.parent.mkdir(parents=True, exist_ok=True)
    notes = "::node[notes]\n::config\nallowed_paths=/old\nblocked_paths=/old\n"
    allowed = work if option == "--block" else work.parent / "another"
    file.write_text(
        f"::node[device_access]\n::config\ntier=guided\n\n{notes}\n"
        f"::node[filesystem]\n::config\nallowed_paths={allowed}\nblocked_paths=/x\n",
        encoding="utf-8",
    )
    before = _reads(private)

    result = _permissions(option, str(private))

    assert result.exit_code == 0, result.output
    assert "Added" in result.output
    assert (before, _reads(private)) == ((True, False) if option == "--block" else (False, True))
    assert notes in file.read_text(encoding="utf-8")


def test_a_folder_that_no_list_can_take_is_a_failure(work: Path, private: Path) -> None:
    file = get_hachi_paths().permissions_file
    file.parent.mkdir(parents=True, exist_ok=True)
    file.write_text(
        "::node[device_access]\n::config\ntier=guided\n\n::node[notes]\n::config\n"
        f"blocked_paths=/old\n\n::node[filesystem]\n::config\nallowed_paths={work}\n",
        encoding="utf-8",
    )
    before = file.read_bytes()

    result = _permissions("--block", str(private))

    assert result.exit_code == 1
    assert "can't find blocked_paths in the filesystem section" in " ".join(result.output.split())
    assert file.read_bytes() == before


def test_a_blocked_folder_that_is_already_there_is_not_added_twice(private: Path) -> None:
    save_permission_tier("guided")
    _permissions("--block", str(private))
    before = get_hachi_paths().permissions_file.read_bytes()

    result = _permissions("--block", str(private))

    assert result.exit_code == 0
    assert "is already in blocked_paths" in " ".join(result.output.split())
    assert get_hachi_paths().permissions_file.read_bytes() == before
