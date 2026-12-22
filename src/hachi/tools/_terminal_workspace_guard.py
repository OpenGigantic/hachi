"""Checks on the folder an allowlisted command runs in.

The command check in `hachi.core.security` sees only the command. A repository's own
config can still name a program for `git status` to run, and an `.npmrc` can send
environment variables to a server. This module reads those files before the command runs,
and builds the environment that turns off what Git would run on its own.

A person who approves a command sees what is unsafe in its folder, and then gets the
command as written.
"""

from __future__ import annotations

import os
import re
import shutil
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Protocol

from hachi.core.errors import PermissionDeniedError
from hachi.core.security import (
    PermissionResult,
    refuse_command,
    refuse_launch,
    run_contained,
    split_command,
)
from hachi.tools._terminal_path_guard import PathGate

if TYPE_CHECKING:
    from collections.abc import Iterator, Mapping

_GIT_TIMEOUT_SEC = 20.0
_MAX_GIT_OUTPUT_BYTES = 64 * 1024 * 1024
_TRUNCATED = re.compile(r"\n\[\.\.\. \d+ bytes truncated \.\.\.\]\n")

# Settings and variables that override whatever a repository's config says.
_GIT_SETTINGS = (
    ("core.fsmonitor", "false"),
    ("core.hooksPath", os.devnull),
    ("safe.bareRepository", "explicit"),
)
_GIT_VARIABLES = {
    "GIT_ALLOW_PROTOCOL": "",  # no remote may be contacted, not even to fetch a missing object
    "GIT_EDITOR": ":",
    "GIT_PAGER": "cat",
    "GIT_TERMINAL_PROMPT": "0",
}
_COMMIT_HOOKS = ("pre-commit", "prepare-commit-msg", "commit-msg")

# Repository settings that can't make an allowed Git command run a program or open a file
# elsewhere, either on their own or because of the overrides above.
_SAFE_SECTIONS = (
    "advice",
    "alias",
    "branch",
    "color",
    "column",
    "credential",
    "fetch",
    "gitflow",
    "gui",
    "http",
    "pull",
    "push",
    "url",
)
_SAFE_SETTINGS: Mapping[str, str] = {
    "author": "email name",
    "commit": "gpgsign verbose",
    "committer": "email name",
    "core": (
        "abbrev autocrlf bare checkstat commentchar commitgraph compression editor eol filemode "
        "fscache fsmonitor hidedotfiles hookspath ignorecase logallrefupdates longpaths "
        "multipackindex pager precomposeunicode preloadindex quotepath repositoryformatversion "
        "safecrlf sharedrepository sparsecheckout sparsecheckoutcone sshcommand symlinks "
        "trustctime untrackedcache whitespace worktree"
    ),
    "diff": "algorithm colormoved context mnemonicprefix noprefix renames",
    "extensions": (
        "objectformat partialclone preciousobjects refstorage relativeworktrees worktreeconfig"
    ),
    "feature": "experimental manyfiles",
    "gc": "auto autodetach",
    "gpg": "format",
    "i18n": "commitencoding",
    "index": "skiphash threads version",
    "init": "defaultbranch",
    "lfs": "repositoryformatversion",
    "lfs.*": "access locksverify",
    "log": "abbrevcommit date decorate follow",
    "maintenance": "auto strategy",
    "merge": "conflictstyle ff",
    "rebase": "autosquash autostash",
    "remote": "pushdefault",
    "remote.*": (
        "fetch gh-resolved mirror partialclonefilter promisor prune push pushurl tagopt url"
    ),
    "rerere": "enabled",
    "status": "branch short showuntrackedfiles",
    "submodule": "active",
    "submodule.*": "active branch ignore url",
    "tag": "gpgsign sort",
    "user": "email name signingkey useconfigonly",
}

_SAFE_NPM_SETTINGS = (
    "access audit audit-level auto-install-peers bin-links color engine-strict fund "
    "ignore-scripts include install-links install-strategy legacy-peer-deps "
    "link-workspace-packages loglevel min-release-age node-linker omit package-lock "
    "prefer-offline prefer-workspace-packages progress public-hoist-pattern registry save "
    "save-dev save-exact save-prefix shamefully-hoist strict-peer-deps strict-peer-dependencies "
    "tag-version-prefix update-notifier"
)


class _BlockedLocationError(PermissionDeniedError):
    """A repository keeps its files or its history in a folder the gate refuses."""


class WorkspaceGate(PathGate, Protocol):
    """The parts of a permission gate that these checks use."""

    @property
    def tier(self) -> str:
        """The active permission tier."""
        ...


@dataclass(frozen=True, slots=True)
class _Repository:
    """Where Git keeps the repository that a folder belongs to."""

    git_dir: Path
    common_dir: Path
    root: Path


def _git_environment() -> dict[str, str]:
    environment = dict(os.environ)  # standard: ignore[env] Git inherits the environment
    count = environment.get("GIT_CONFIG_COUNT", "")
    first = int(count) if count.isdigit() else 0
    for index, (key, value) in enumerate(_GIT_SETTINGS, start=first):
        environment[f"GIT_CONFIG_KEY_{index}"] = key
        environment[f"GIT_CONFIG_VALUE_{index}"] = value
    environment["GIT_CONFIG_COUNT"] = str(first + len(_GIT_SETTINGS))
    return environment | _GIT_VARIABLES


def _git(folder: Path, environment: Mapping[str, str] | None, *args: str) -> str | None:
    """Return the output of a Git command that runs nothing else, or None if it failed."""
    result = run_contained(
        ["git", *args],
        cwd=folder,
        timeout=_GIT_TIMEOUT_SEC,
        env=environment,
        max_output=_MAX_GIT_OUTPUT_BYTES,
    )
    if result.timed_out or _TRUNCATED.search(result.stdout):
        raise PermissionDeniedError(f"The Git repository in '{folder}' is too large to check.")
    return result.stdout if result.returncode == 0 else None


def _find_repository(folder: Path, environment: Mapping[str, str]) -> _Repository | None:
    git_dir = _git(folder, environment, "rev-parse", "--absolute-git-dir")
    if git_dir is None:
        return None
    paths = _git(
        folder,
        environment,
        "rev-parse",
        "--path-format=absolute",
        "--git-common-dir",
        "--show-toplevel",
    )
    lines = paths.splitlines() if paths else []
    if len(lines) != 2:
        raise PermissionDeniedError(f"'{folder}' isn't the working tree of a Git repository.")
    return _Repository(Path(git_dir.removesuffix("\n")), Path(lines[0]), Path(lines[1]))


def _check_locations(gate: PathGate, repository: _Repository) -> None:
    """Refuse a repository whose files or history are in a folder the gate doesn't allow."""
    objects = repository.common_dir / "objects"
    for path in (repository.root, repository.git_dir, repository.common_dir, objects):
        decision = gate.check_path(str(path), "list")
        if not decision.allowed:
            raise _BlockedLocationError(decision.reason)
    if (objects / "info" / "alternates").exists():
        raise PermissionDeniedError(
            f"The Git repository in '{repository.root}' reads objects from another repository, "
            "which can bypass your filesystem rules."
        )


def _is_safe_setting(key: str) -> bool:
    section, _, rest = key.partition(".")
    _, has_subsection, name = rest.rpartition(".")
    group = f"{section}.*" if has_subsection else section
    return section in _SAFE_SECTIONS or name in _SAFE_SETTINGS.get(group, "").split()


def _check_settings(folder: Path, environment: Mapping[str, str]) -> None:
    """Refuse a repository whose own config has a setting that isn't known to be safe."""
    listing = _git(folder, environment, "config", "--list", "--show-scope", "--name-only", "-z")
    fields = listing.split("\0") if listing else []
    settings = list(zip(fields[::2], fields[1::2], strict=False))
    if ("command", "core.fsmonitor") not in settings:
        raise PermissionDeniedError(
            f"Hachi couldn't read the Git config of the repository in '{folder}'. The config "
            "may be damaged, or Git may be older than 2.31."
        )
    for scope, key in settings:
        if scope in {"local", "worktree"} and not _is_safe_setting(key):
            raise PermissionDeniedError(
                f"The Git config of the repository in '{folder}' sets '{key}'. That setting "
                "isn't known to be safe, and Git settings can run arbitrary code."
            )


def _nested_repositories(
    folder: Path, repository: _Repository, environment: Mapping[str, str]
) -> Iterator[Path]:
    """Yield the checked-out submodules, because Git runs itself inside each of them."""
    listing = _git(
        folder,
        environment,
        "-c",
        "core.quotePath=false",
        "ls-files",
        "--stage",
        "--full-name",
        ":/",
    )
    if listing is None:
        raise PermissionDeniedError(f"Hachi couldn't list the submodules of '{folder}'.")
    for line in listing.split("\n"):
        if not line.startswith("160000 "):
            continue
        name = line.partition("\t")[2]
        if name.startswith('"') or "\ufffd" in name:
            raise PermissionDeniedError(f"Hachi can't check the submodule {name}.")
        if (repository.root / name / ".git").exists():
            yield repository.root / name


def _check_commit_hooks(folder: Path) -> None:
    """Refuse a commit that would skip a hook the repository relies on."""
    hooks = _git(folder, None, "rev-parse", "--path-format=absolute", "--git-path", "hooks")
    if hooks is None:
        return
    paths = (Path(hooks.removesuffix("\n")) / name for name in _COMMIT_HOOKS)
    active = [path.name for path in paths if path.is_file() and os.access(path, os.X_OK)]
    if active:
        raise PermissionDeniedError(
            f"This repository runs hooks on commit ({', '.join(active)}), and a hook can run "
            "arbitrary code. Commit from your own terminal instead."
        )


def _check_git(gate: PathGate, args: list[str], folder: Path) -> None:
    if args == ["--version"] or shutil.which("git") is None:
        return
    environment = _git_environment()
    pending = [folder]
    checked: set[_Repository] = set()
    while pending:
        current = pending.pop()
        repository = _find_repository(current, environment)
        if repository is None:
            if current == folder:
                return
            raise PermissionDeniedError(f"Hachi couldn't check the submodule in '{current}'.")
        if repository in checked:
            continue
        checked.add(repository)
        _check_locations(gate, repository)
        _check_settings(current, environment)
        pending.extend(_nested_repositories(current, repository, environment))
    if "commit" in args[:2]:
        _check_commit_hooks(folder)


def _check_npmrc(folder: Path) -> None:
    """Refuse a project `.npmrc` with a setting that isn't known to be safe."""
    for parent in (folder, *folder.parents):
        npmrc = parent / ".npmrc"
        if parent == Path.home() or not npmrc.is_file():
            continue
        text = npmrc.read_text(encoding="utf-8", errors="replace")
        lines = (line.strip() for line in text.splitlines())
        keys = [
            line.partition("=")[0].strip().removesuffix("[]")
            for line in lines
            if line and not line.startswith(("#", ";"))
        ]
        unsafe = [
            key
            for key in keys
            if key not in _SAFE_NPM_SETTINGS.split() and not re.fullmatch(r"@[\w.-]+:registry", key)
        ]
        if unsafe or "${" in text:
            what = f"sets '{unsafe[0]}'" if unsafe else "reads environment variables"
            raise PermissionDeniedError(
                f"'{npmrc}' {what}, which can run arbitrary code or bypass your filesystem rules."
            )


def _is_checked(gate: WorkspaceGate, command: str) -> bool:
    """Return whether the command is in a form that runs without a person approving it."""
    return gate.tier != "unrestricted" and refuse_command(command) is None


def check_workspace(
    gate: WorkspaceGate, command: str, cwd: str, *, for_approval: bool = False
) -> PermissionResult:
    """Check what the command would find in its working directory.

    Args:
        gate: The permission gate of the session.
        command: The command, as the agent wrote it.
        cwd: The working directory it would run in.
        for_approval: Whether a person decides about the command. They need to know what is
            unsafe in the folder even when the form of the command needs approval as well.

    Returns:
        A denial if the folder is unsafe for the command. The denial is final if the gate
        refuses the folder that holds the repository.
    """
    folder = Path(cwd).resolve()
    stem, args = split_command(command)
    checked = _is_checked(gate, command) or (for_approval and gate.tier != "unrestricted")
    if not folder.is_dir() or not checked:
        return PermissionResult(True, "The command check decides about this command.")
    try:
        if stem == "git":
            _check_git(gate, args, folder)
        elif stem in {"npm", "npx"}:
            _check_npmrc(folder)
        refusal = refuse_launch(command, folder)
    except _BlockedLocationError as exc:
        return PermissionResult.refused(str(exc))
    except (PermissionDeniedError, OSError) as exc:
        refusal = str(exc)
    return PermissionResult(refusal is None, refusal or f"'{folder}' is safe for this command.")


def command_environment(gate: WorkspaceGate, command: str) -> dict[str, str] | None:
    """Return the environment the command must run with, or None to inherit Hachi's.

    Args:
        gate: The permission gate of the session.
        command: An allowed command, as the agent wrote it.

    Returns:
        Overrides that keep Git from running what a repository's config names, or None.
    """
    if split_command(command)[0] != "git" or not _is_checked(gate, command):
        return None
    return _git_environment()
