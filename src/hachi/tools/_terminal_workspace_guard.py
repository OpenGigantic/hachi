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
    blocked_folder_in,
    is_harmless_git_command,
    path_candidates,
    refuse_command,
    refuse_launch,
    run_contained,
    split_command,
)
from hachi.tools._npm_project_check import places_npm_reads
from hachi.tools._terminal_path_guard import PathGate

if TYPE_CHECKING:
    from collections.abc import Iterator, Mapping

_GIT_TIMEOUT_SEC = 20.0
_MAX_GIT_OUTPUT_BYTES = 64 * 1024 * 1024
_TRUNCATED = re.compile(r"\n\[\.\.\. \d+ bytes truncated \.\.\.\]\n")

# Settings and variables that override whatever a repository's config says.
_GIT_SETTINGS = (
    ("commit.verbose", "false"),  # else a commit can show the changes in a blocked folder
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
_MAX_LINKS = 20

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
# Settings that are safe only because the overrides above turn them off.
_OVERRIDDEN = re.compile(
    r"(alias|credential|http|url)\..*|core\.(editor|fsmonitor|hookspath|pager|sshcommand)"
)

_SAFE_NPM_SETTINGS = (
    "access audit audit-level auto-install-peers bin-links color engine-strict fund "
    "ignore-scripts include install-links install-strategy legacy-peer-deps "
    "link-workspace-packages loglevel min-release-age node-linker omit package-lock "
    "prefer-offline prefer-workspace-packages progress public-hoist-pattern registry save "
    "save-dev save-exact save-prefix shamefully-hoist strict-peer-deps strict-peer-dependencies "
    "tag-version-prefix update-notifier"
)


class _BlockedLocationError(PermissionDeniedError):
    """Git could reach a folder that no approval opens."""


class WorkspaceGate(PathGate, Protocol):
    """The parts of a permission gate that these checks use."""

    @property
    def tier(self) -> str:
        """The active permission tier."""
        ...

    @property
    def blocked_folders(self) -> tuple[Path, ...]:
        """The folders that no approval opens."""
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


def _check_locations(gate: PathGate, repository: _Repository) -> str | None:
    """Return what is wrong with where a repository keeps its files and its history.

    Raises:
        _BlockedLocationError: If one of the places is in a folder the gate doesn't allow.
    """
    objects = repository.common_dir / "objects"
    if not (repository.root / ".git").exists():
        # The blocked folders in it would go unnoticed.
        return f"The Git repository in '{repository.git_dir}' keeps its files somewhere else."
    for path in (repository.root, repository.git_dir, repository.common_dir, objects):
        _require(gate, path, "list")
    for target in _links_leading_out(repository):
        _require(gate, target, "write")
    if (objects / "info" / "alternates").exists():
        return (
            f"The Git repository in '{repository.root}' reads objects from another repository, "
            "which can bypass your filesystem rules."
        )
    return None


def _require(gate: PathGate, path: Path, operation: str) -> None:
    decision = gate.check_path(str(path), operation)
    if not decision.allowed:
        raise _BlockedLocationError(decision.reason)


def _links_leading_out(repository: _Repository) -> list[Path]:
    """Return where links in the repository's own data lead, if that is somewhere else.

    Git writes its messages, logs, and objects through such a link (BB-501).
    """
    own = {repository.git_dir.resolve(), repository.common_dir.resolve()}
    entries = (
        Path(folder, name)
        for start in own
        for folder, folders, files in os.walk(start)
        for name in (*folders, *files)
    )
    targets = dict.fromkeys(entry.resolve() for entry in entries if entry.is_symlink())
    outside = [path for path in targets if own.isdisjoint((path, *path.parents))]
    if len(outside) > _MAX_LINKS:
        raise PermissionDeniedError(
            f"The data of the Git repository in '{repository.root}' has {len(outside)} links to "
            "other places, which can bypass your filesystem rules."
        )
    return outside


def _is_safe_setting(key: str, *, as_written: bool) -> bool:
    if as_written and _OVERRIDDEN.fullmatch(key):
        return False
    section, _, rest = key.partition(".")
    _, has_subsection, name = rest.rpartition(".")
    group = f"{section}.*" if has_subsection else section
    return section in _SAFE_SECTIONS or name in _SAFE_SETTINGS.get(group, "").split()


def _unsafe_settings(
    folder: Path, environment: Mapping[str, str], *, as_written: bool
) -> str | None:
    """Return which settings of a repository's own config aren't known to be safe."""
    # An include counts as unsafe itself, so what it includes doesn't have to be read.
    options = ("--list", "--no-includes", "--show-scope", "--name-only", "-z")
    listing = _git(folder, environment, "config", *options)
    fields = listing.split("\0") if listing else []
    settings = list(zip(fields[::2], fields[1::2], strict=False))
    if ("command", "core.fsmonitor") not in settings:
        return (
            f"Hachi couldn't read the Git config of the repository in '{folder}'. The config "
            "may be damaged, or Git may be older than 2.31."
        )
    unsafe = dict.fromkeys(
        f"'{key}'"
        for scope, key in settings
        if scope in {"local", "worktree"} and not _is_safe_setting(key, as_written=as_written)
    )
    if not unsafe:
        return None
    return (
        f"The Git config of the repository in '{folder}' sets {', '.join(unsafe)}. That isn't "
        "known to be safe, and Git settings can run arbitrary code."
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


def _active_hooks(folder: Path) -> list[str]:
    """Return the hooks that Git would run in *folder* if nothing turned them off."""
    hooks = _git(folder, None, "rev-parse", "--path-format=absolute", "--git-path", "hooks")
    place = Path(hooks.removesuffix("\n")) if hooks else None
    if place is None or not place.is_dir():
        return []
    return sorted(
        path.name
        for path in place.iterdir()
        if path.suffix != ".sample" and path.is_file() and os.access(path, os.X_OK)
    )


def _find_repositories(
    gate: PathGate, folder: Path, environment: Mapping[str, str]
) -> tuple[list[Path], list[str]]:
    """Return the folders whose repositories Git would use, and what is wrong with the places.

    Raises:
        PermissionDeniedError: If Hachi can't check one of them.
    """
    problems: list[str] = []
    pending = [folder]
    checked: dict[_Repository, Path] = {}
    while pending:
        current = pending.pop()
        repository = _find_repository(current, environment)
        if repository is None:
            if current == folder:
                break
            raise PermissionDeniedError(f"Hachi couldn't check the submodule in '{current}'.")
        if repository in checked:
            continue
        checked[repository] = current
        problem = _check_locations(gate, repository)
        problems += [problem] if problem else []
        pending.extend(_nested_repositories(current, repository, environment))
    return list(checked.values()), problems


def _reachable_folders(
    folder: Path, args: list[str], environment: Mapping[str, str]
) -> Iterator[Path]:
    """Yield the folders that Git can read files from, or whose files it has a copy of.

    These are the folders that the command names, and the working folders that Git reports for
    each repository. Git is asked because a subfolder, a linked working folder, and a folder that
    only looks like a repository can't be told apart by their names (BB-528). It doesn't report
    everything: a working folder that was moved is missing, and so is where a copy came from.
    """
    words = (folder / name for word in args for name in path_candidates(word))
    named = [place.resolve() for place in words if _is_folder(place)]
    yield from named  # Outside a repository, Git can still compare two folders.
    for place in dict.fromkeys((folder, *named)):
        root = _git(place, environment, "rev-parse", "--show-toplevel")
        if root is not None:
            yield Path(root.removesuffix("\n"))
        listing = _git(place, environment, "worktree", "list", "--porcelain") or ""
        if root is None and not listing:
            yield place  # Without a repository, Git can still search the folder.
        for line in listing.splitlines():
            if line.startswith("worktree "):
                yield Path(line.removeprefix("worktree "))


def _is_folder(path: Path) -> bool:
    try:
        return path.is_dir()
    except (OSError, ValueError):  # A revision or a text that can't be a name.
        return False


def _check_git(gate: WorkspaceGate, args: list[str], folder: Path, *, as_written: bool) -> None:
    """Refuse what could show a blocked folder, and a repository that could run a program.

    Next to a blocked folder, nothing runs as written. An approval would bring back the
    settings and hooks of the repository, and these can show or copy any file.

    Args:
        gate: The permission gate, or the review that collects what to ask about.
        args: The words after ``git``.
        folder: The folder it would run in.
        as_written: Whether the command would run without the overrides of
            :func:`_git_environment`, so that everything they turn off has to be named.

    Raises:
        PermissionDeniedError: If the repository is unsafe for the command.
    """
    if args == ["--version"] or shutil.which("git") is None:
        return
    places = _reachable_folders(folder, args, _git_environment())
    exposure = blocked_folder_in(places, gate.blocked_folders)
    if exposure is not None and (
        as_written or not is_harmless_git_command(args, folder, gate.blocked_folders)
    ):
        raise _BlockedLocationError(
            f"{exposure}, and this command could show or copy its files. Simple forms of git "
            "status, log, add, commit, branch, and tag work, if add and commit name each file. "
            "A new repository needs a folder of its own. This restriction cannot be overridden."
        )
    try:
        _check_repository(gate, args, folder, as_written=as_written)
    except PermissionDeniedError as exc:
        if exposure is None or isinstance(exc, _BlockedLocationError):
            raise
        raise _BlockedLocationError(f"{exc} Nobody can approve that, because {exposure}.") from exc


def _check_repository(gate: PathGate, args: list[str], folder: Path, *, as_written: bool) -> None:
    """Refuse a repository in which the command could do more than its form says.

    Args:
        gate: The permission gate, or the review that collects what to ask about.
        args: The words after ``git``.
        folder: The folder it would run in.
        as_written: Whether the command would run without the overrides of
            :func:`_git_environment`, so that everything they turn off has to be named.
    """
    environment = _git_environment()
    folders, problems = _find_repositories(gate, folder, environment)
    if as_written and not folders and _git(folder, None, "rev-parse", "--absolute-git-dir"):
        problems.append(
            f"'{folder}' is in a bare Git repository, and its settings weren't checked."
        )
    problems += _find_risks(folders, args, environment, as_written=as_written)
    if problems and not as_written:
        # Who approves these gets the command as written, so name what else would run then.
        problems += _find_risks(folders, args, environment, as_written=True)
    if problems:
        raise PermissionDeniedError(" ".join(dict.fromkeys(problems)))


def _find_risks(
    folders: list[Path], args: list[str], environment: Mapping[str, str], *, as_written: bool
) -> list[str]:
    """Return what in the repositories could run a program."""
    risks = [_unsafe_settings(folder, environment, as_written=as_written) for folder in folders]
    active = dict.fromkeys(name for folder in folders for name in _active_hooks(folder))
    if as_written and active:
        risks.append(f"This repository has hooks ({', '.join(active)}) that can run any code.")
    on_commit = [name for name in active if name in _COMMIT_HOOKS]
    if on_commit and not as_written and "commit" in args[:2]:
        # A commit without its hooks would skip checks that the repository relies on.
        risks.append(
            f"This repository runs hooks on commit ({', '.join(on_commit)}), and a hook can run "
            "arbitrary code. Commit from your own terminal instead."
        )
    return [risk for risk in risks if risk is not None]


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
            _check_git(gate, args, folder, as_written=not _is_checked(gate, command))
        elif stem in {"npm", "npx"}:
            _check_npmrc(folder)
            for place in places_npm_reads(folder):
                _require(gate, place, "read")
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
