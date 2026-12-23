"""Tests for measuring another version of Hachi, against a small git repository."""

from __future__ import annotations

import os
import subprocess
from pathlib import Path

import pytest

from benchmarks.longmemeval import code_version
from benchmarks.longmemeval.code_version import (
    UnknownVersionError,
    find_source,
    rerun_with,
    source_root,
)


@pytest.fixture
def repo(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    root = tmp_path / "repo"
    module = root / "src" / "hachi" / "core.py"
    module.parent.mkdir(parents=True)
    monkeypatch.setattr(code_version, "_REPO", root)
    _git(root, "init", "--quiet")
    for text in ("old", "new"):
        module.write_text(text, encoding="utf-8")
        _git(root, "add", ".")
        _git(root, "commit", "--quiet", "--no-verify", "-m", text)
    module.write_text("not committed", encoding="utf-8")
    return root


def _git(root: Path, *args: str) -> str:
    identity = ["-c", "user.name=t", "-c", "user.email=t@example.com", "-c", "commit.gpgsign=false"]
    command = ["git", *identity, *args]
    return subprocess.run(command, cwd=root, check=True, capture_output=True, text=True).stdout


def test_a_revision_is_read_from_git_and_a_folder_as_it_is(repo: Path, tmp_path: Path) -> None:
    exports = tmp_path / "work" / "code"

    name, source = find_source("HEAD~1", exports)
    again = find_source(name, exports)
    folder_name, folder_source = find_source(str(repo), exports)

    assert (source / "hachi" / "core.py").read_text("utf-8") == "old"
    assert name == _git(repo, "rev-parse", "HEAD~1")[:12]
    assert again == (name, source)
    assert [path.name for path in exports.iterdir()] == [name]
    assert (folder_source / "hachi" / "core.py").read_text("utf-8") == "not committed"
    assert folder_name == str(repo.resolve())


@pytest.mark.parametrize("version", ["no-such-branch", "--help", "/no/such/folder"])
def test_an_unknown_version_is_refused(repo: Path, tmp_path: Path, version: str) -> None:
    with pytest.raises(UnknownVersionError, match="neither a git revision nor a folder"):
        find_source(version, tmp_path / "code")


def test_a_rerun_loads_the_other_version_and_never_repeats_itself(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = Path(code_version.__file__).parents[2]

    assert rerun_with(repo / "src", ["--help"]) == 0
    monkeypatch.setenv("PYTHONPATH", os.pathsep.join([str(tmp_path), str(repo)]))
    with pytest.raises(RuntimeError, match="instead of"):
        rerun_with(tmp_path, ["--help"])


def test_this_process_measures_the_code_that_it_imported() -> None:
    assert (source_root() / "hachi" / "core").is_dir()
