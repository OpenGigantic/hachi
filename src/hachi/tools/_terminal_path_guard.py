"""Filesystem path permission checks for allowlisted terminal commands."""

from __future__ import annotations

import os
import re
from pathlib import Path, PurePath
from typing import Protocol

from hachi.core.config import read_env
from hachi.core.security import command_words, path_candidates
from hachi.tools._copy_or_move import plan_transfers
from hachi.tools._native_commands import (
    NativeCommandError,
    is_native,
    locate_entry,
    program_name,
    read_native_call,
)

_READ_STEMS: frozenset[str] = frozenset({"cat", "type", "head", "tail"})
_LIST_STEMS: frozenset[str] = frozenset({"ls", "dir", "find", "tree"})
_WRITE_STEMS: frozenset[str] = frozenset({"mkdir", "md", "touch"})
_REMOVE_STEMS: frozenset[str] = frozenset({"rm", "del", "erase", "rmdir", "rd"})
_COPY_STEMS: frozenset[str] = frozenset({"cp", "copy"})
_MOVE_STEMS: frozenset[str] = frozenset({"mv", "move", "ren", "rename"})
_NON_PATH_STEMS: frozenset[str] = frozenset(
    {"echo", "pwd", "cd", "cls", "clear", "whoami", "hostname", "ping", "which", "where"}
)
_CODE_EXEC_STEMS: frozenset[str] = frozenset({"python", "python3", "node", "bash", "sh", "zsh"})
_FS_CWD_STEMS: frozenset[str] = (
    _READ_STEMS
    | _LIST_STEMS
    | _WRITE_STEMS
    | _REMOVE_STEMS
    | _COPY_STEMS
    | _MOVE_STEMS
    | frozenset(
        {
            "git",
            "code",
            "open",
            "xdg-open",
            "explorer",
            "start",
            "notepad",
            "bash",
            "sh",
            "zsh",
            "powershell",
            "pwsh",
        }
    )
)

_GIT_READ_SUBCOMMANDS: frozenset[str] = frozenset(
    {
        "blame",
        "cat-file",
        "check-ignore",
        "describe",
        "diff",
        "diff-files",
        "diff-index",
        "diff-tree",
        "for-each-ref",
        "grep",
        "log",
        "ls-files",
        "rev-list",
        "rev-parse",
        "shortlog",
        "show",
        "show-ref",
        "status",
        "symbolic-ref",
    }
)
_GIT_DELETE_SUBCOMMANDS: frozenset[str] = frozenset({"clean", "rm"})
_GIT_GLOBAL_VALUE_FLAGS: frozenset[str] = frozenset(
    {"-c", "--config-env", "--exec-path", "--git-dir", "--namespace", "--work-tree"}
)
# The word after each of these is text, and never a path. With the subcommand, because another
# one could read the same word as a path.
_GIT_TEXT_OPTIONS = {
    "commit": frozenset({"-m", "-am", "-qm", "--message", "--author", "--date"}),
    "diff": frozenset({"-S", "-G"}),
    "grep": frozenset({"-e"}),
    "log": frozenset(
        {"-S", "-G", "--grep", "--author", "--committer", "--since", "--until", "--after"}
        | {"--before"}
    ),
    "show": frozenset({"-S", "-G"}),
    "tag": frozenset({"-m", "--message"}),
}
_LIKE_AN_OPTION = re.compile(r"-[^\s\d]")


class _PathDecision(Protocol):
    @property
    def allowed(self) -> bool: ...

    @property
    def reason(self) -> str: ...


class PathGate(Protocol):
    """Minimal PermissionGate protocol needed to check resolved command paths."""

    def check_path(self, path: str, operation: str) -> _PathDecision:
        """Check whether *path* is permitted for *operation*."""
        ...


def _paths_in(words: list[str], folder: Path) -> list[str]:
    """Return everything in *words* that a program could open as a path.

    Hachi can't know how another program reads its options. So a word counts as a path unless
    it can't be one: the value of an option, a word that a file is named like, and everything
    after ``--`` (BB-499). A word such as ``5`` is then a path in the folder, which is allowed.
    """
    paths: list[str] = []
    for index, word in enumerate(words):
        if word == "--":
            return [*paths, *words[index + 1 :]]
        paths.extend(path_candidates(word))
        if word.startswith("-") and _exists(word, folder):
            paths.append(word)
    return paths


def _exists(word: str, folder: Path) -> bool:
    try:
        return os.path.lexists(folder / word)
    except (OSError, ValueError):
        return False


def _resolve_against(token: str, effective_cwd: Path) -> Path:
    return (effective_cwd / token).resolve()


def _check_all(gate: PathGate, targets: list[Path], operation: str) -> str | None:
    for target in targets:
        decision = gate.check_path(str(target), operation)
        if not decision.allowed:
            return f"Permission Denied: {decision.reason}"
    return None


def _check_copy_or_move(
    gate: PathGate,
    args: list[str],
    effective_cwd: Path,
    *,
    is_move: bool,
    force: bool = False,
) -> str | None:
    if len(args) < 2:
        return None
    srcs = [_resolve_against(tok, effective_cwd) for tok in args[:-1]]
    dst = _resolve_against(args[-1], effective_cwd)
    denied = _check_all(gate, [dst], "write")
    if denied is None and is_move:
        # Allow a plain, non-overwriting move when both source and destination
        # are inside allowed writable folders (issue #1012). A link leaves the
        # folder it is in, so check that folder too, not only what it points to.
        if not force and not os.path.lexists(dst):
            entries = [locate_entry(tok, effective_cwd) for tok in args[:-1]]
            link_folders = [entry.parent for entry in entries if entry.is_symlink()]
            if (
                _check_all(gate, link_folders, "write") is None
                and _check_all(gate, srcs, "write") is None
            ):
                return None
        return _check_removals(gate, args[:-1], effective_cwd)
    # Not "read", because the size limit is for text that Hachi shows (BB-517).
    return denied or _check_all(gate, srcs, "list")


def _check_removals(gate: PathGate, args: list[str], effective_cwd: Path) -> str | None:
    """Check entries that will leave their folder.

    Removing or moving a link changes the folder that the link is in, wherever it points to.
    """
    entries = [locate_entry(tok, effective_cwd) for tok in args]
    folders = [entry.parent for entry in entries if entry.is_symlink()]
    return _check_all(gate, folders, "write") or _check_all(gate, entries, "delete")


def _check_transfers(
    gate: PathGate, stem: str, words: list[str], effective_cwd: Path
) -> str | None:
    """Check the named paths of a copy or a move, and then each entry that it would touch."""
    is_known = is_native(stem)
    if is_known:
        call = read_native_call(stem, words)
        args = list(call.operands)
        force = "f" in call.options
    else:
        args = _paths_in(words, effective_cwd)
        force = True  # Unknown/non-native move command: keep delete gating.
    denied = _check_copy_or_move(
        gate, args, effective_cwd, is_move=stem in _MOVE_STEMS, force=force
    )
    if denied is not None or not is_known:
        return denied
    try:
        transfers = plan_transfers(stem, words, effective_cwd)
    except NativeCommandError:
        return None  # Nothing will be copied or moved, and the command's result will say why.
    return _check_all(gate, [transfer.destination for transfer in transfers], "write")


def _extract_git_dir_flag(tok: str) -> tuple[str | None, bool]:
    """Return ``(flag_value_if_inline, expects_next_token)`` for git directory flags."""
    if tok == "-C":
        return None, True
    if tok.startswith("-C") and len(tok) > 2:
        return tok[2:], False
    for prefix in ("--git-dir", "--work-tree", "--exec-path"):
        if tok == prefix:
            return None, True
        if tok.startswith(f"{prefix}="):
            return next(iter(path_candidates(tok)), ""), False
    return None, False


def _git_ref_op(subcommand: str, operands: list[str]) -> str:
    delete_flags = ("-d", "-D", "--delete") if subcommand == "branch" else ("-d", "--delete")
    if any(flag in operands for flag in delete_flags):
        return "delete"
    write_flags = {"-m", "-M", "-c", "-C", "--set-upstream-to"} if subcommand == "branch" else set()
    if any(not o.startswith("-") or o in write_flags for o in operands):
        return "write"
    return "list"


def _git_required_op(subcommand: str, operands: list[str]) -> str:
    if subcommand in _GIT_DELETE_SUBCOMMANDS:
        return "delete"
    if subcommand in {"branch", "tag"}:
        return _git_ref_op(subcommand, operands)
    if subcommand in _GIT_READ_SUBCOMMANDS:
        return "read"
    return "write"


def _parse_git_invocation(
    args: list[str], base_cwd: Path
) -> tuple[Path, list[Path], str, list[str]]:
    """Return ``(git_cwd, dir_overrides, subcommand, subcommand_args)``."""
    git_cwd = base_cwd
    dir_overrides: list[Path] = []
    idx = 0
    while idx < len(args):
        tok = args[idx]
        inline_val, needs_next = _extract_git_dir_flag(tok)
        if tok == "-C":
            if idx + 1 < len(args):
                git_cwd = _resolve_against(args[idx + 1], git_cwd)
                dir_overrides.append(git_cwd)
                idx += 2
                continue
        elif tok.startswith("-C") and len(tok) > 2 and inline_val:
            git_cwd = _resolve_against(inline_val, git_cwd)
            dir_overrides.append(git_cwd)
            idx += 1
            continue
        elif needs_next:
            if idx + 1 < len(args):
                dir_overrides.append(_resolve_against(args[idx + 1], git_cwd))
                idx += 2
                continue
        elif inline_val is not None:
            dir_overrides.append(_resolve_against(inline_val, git_cwd))
            idx += 1
            continue
        elif tok in _GIT_GLOBAL_VALUE_FLAGS:
            idx += 2
            continue
        elif tok.startswith("-"):
            idx += 1
            continue
        else:
            return git_cwd, dir_overrides, tok.lower(), args[idx + 1 :]
        idx += 1
    return git_cwd, dir_overrides, "", []


def _split_texts(subcommand: str, words: list[str]) -> tuple[list[str], list[str]]:
    """Return the words of a Git command that can hold a path, and those that are text."""
    options = _GIT_TEXT_OPTIONS.get(subcommand, frozenset())
    kept: list[str] = []
    texts: list[str] = []
    rest = iter(words)
    for word in rest:
        if word == "--":
            return [*kept, word, *rest], texts
        is_joined = word[:2] in options and not word.startswith("--")  # as in `-S/api`
        if word in options:
            text = next(rest, "")
            texts.append(text)
            if _LIKE_AN_OPTION.match(text):
                kept.append(text)
        elif is_joined or word.partition("=")[0] in options:
            texts.append(word)
        else:
            kept.append(word)
    return kept, texts


def _paths_in_texts(texts: list[str], folder: Path) -> list[Path]:
    """Return what Git would use as a path if an option before a text had taken its option.

    Then the whole word is a path. Git can create it only if it's joined to the option.
    """
    return [
        _resolve_against(text, folder)
        for text in texts
        if _exists(text, folder) or (text.startswith("-") and ".." in text)
    ]


def _check_git_operands(
    gate: PathGate, subcommand: str, sub_args: list[str], git_cwd: Path, op: str
) -> str | None:
    words, texts = _split_texts(subcommand, sub_args)
    denied = _check_all(gate, _paths_in_texts(texts, git_cwd), op)
    if denied is not None:
        return denied
    # The path in `HEAD:../a` starts after the colon.
    named = [word.partition(":")[2] for word in words if ".." in word.partition(":")[2]]
    words = [*words, *named]
    outputs = [word for word in words if word.startswith("--output=")]
    denied = _check_words(gate, outputs, git_cwd, "write")
    if denied is None and subcommand in {"init", "clone"}:
        return _check_words(gate, words, git_cwd, "write")
    return denied or _check_words(gate, words, git_cwd, op)


def _check_words(gate: PathGate, words: list[str], folder: Path, operation: str) -> str | None:
    paths = [word for word in _paths_in(words, folder) if word and word != os.devnull]
    return _check_all(gate, [_resolve_against(word, folder) for word in paths], operation)


def _check_git_paths(gate: PathGate, argv: list[str], effective_cwd: Path) -> str | None:
    git_cwd, dir_overrides, subcommand, sub_args = _parse_git_invocation(argv[1:], effective_cwd)
    op = _git_required_op(subcommand, sub_args) if subcommand else "list"
    cwd_op = op if op in {"write", "delete"} else "list"
    denied = _check_all(gate, dir_overrides or [git_cwd], cwd_op)
    if denied is not None:
        return denied
    return _check_git_operands(gate, subcommand, sub_args, git_cwd, op)


def _check_generic_path_args(
    gate: PathGate, stem: str, args: list[str], effective_cwd: Path
) -> str | None:
    if stem in _NON_PATH_STEMS:
        return None
    is_code = [False, *(stem in _CODE_EXEC_STEMS and tok in {"-c", "-e", "--eval"} for tok in args)]
    words = [tok for tok, is_skipped in zip(args, is_code, strict=False) if not is_skipped]
    return _check_words(gate, words, effective_cwd, "read")


def _check_cwd(gate: PathGate, stem: str, raw_cwd: str) -> tuple[Path | None, str | None]:
    if raw_cwd.startswith(("\\\\", "//")):
        decision = gate.check_path(raw_cwd, "list")
        return (None, None) if decision.allowed else (None, f"Permission Denied: {decision.reason}")

    effective_cwd = Path(raw_cwd or ".").expanduser().resolve()
    decision = gate.check_path(str(effective_cwd), "list")
    if not decision.allowed:
        is_unrestricted = getattr(gate, "tier", None) == "unrestricted"
        is_blocked = "blocked directory" in decision.reason
        if is_blocked:
            return None, f"Permission Denied: {decision.reason}"
        if not is_unrestricted or stem in _FS_CWD_STEMS:
            return None, (
                f"Permission Denied: '{effective_cwd}' is not in your allowed directories, so no "
                "command can run there. Set cwd to an allowed folder."
            )
    return effective_cwd, None


def _check_command_paths(
    gate: PathGate, stem: str, argv: list[str], effective_cwd: Path
) -> str | None:
    if stem == "git":
        return _check_git_paths(gate, argv, effective_cwd)

    if stem in _COPY_STEMS or stem in _MOVE_STEMS:
        return _check_transfers(gate, stem, argv[1:], effective_cwd)
    if stem in _LIST_STEMS and not is_native(stem):
        return _check_words(gate, ["." if len(argv) == 1 else "", *argv[1:]], effective_cwd, "list")
    if not is_native(stem):
        return _check_generic_path_args(gate, stem, argv[1:], effective_cwd)
    call = read_native_call(stem, argv[1:])
    operands = list(call.operands)
    if stem in _REMOVE_STEMS:
        return _check_removals(gate, operands, effective_cwd)
    is_list = stem in _LIST_STEMS or (stem in {"head", "tail"} and call.shows_an_end)
    operation = "list" if is_list else "write" if stem in _WRITE_STEMS else "read"
    targets = [_resolve_against(word, effective_cwd) for word in operands or ["."]]
    return _check_all(gate, targets, operation)


def names_another_repository(command: str) -> bool:
    """Return whether *command* points Git at a repository outside its working folder.

    The checks on a repository look at the working folder, so Git has to use that one.
    """
    words = command_words(command)
    if not words or PurePath(program_name(words[0])).stem != "git":
        return False
    return bool(_parse_git_invocation(words[1:], Path())[1])


_TERMINAL_ENV_ALLOWLIST: tuple[str, ...] = (
    "PATH",
    "HOME",
    "USER",
    "LOGNAME",
    "SHELL",
    "TERM",
    "LANG",
    "LC_ALL",
    "LC_CTYPE",
    "TZ",
    "TMPDIR",
    "TMP",
    "TEMP",
    "XDG_RUNTIME_DIR",
    "XDG_CONFIG_HOME",
    "XDG_DATA_HOME",
    "XDG_CACHE_HOME",
    "XDG_STATE_HOME",
    "SYSTEMROOT",
    "WINDIR",
    "COMSPEC",
    "USERPROFILE",
    "HOMEDRIVE",
    "HOMEPATH",
    "APPDATA",
    "LOCALAPPDATA",
    "PATHEXT",
    "ProgramData",
    "ProgramFiles",
    "ProgramFiles(x86)",
    "NUMBER_OF_PROCESSORS",
    "PROCESSOR_ARCHITECTURE",
    "VIRTUAL_ENV",
    "CONDA_PREFIX",
    "UV_CACHE_DIR",
    "EDITOR",
    "VISUAL",
    "PAGER",
    "NO_COLOR",
    "FORCE_COLOR",
    "GIT_AUTHOR_NAME",
    "GIT_AUTHOR_EMAIL",
    "GIT_COMMITTER_NAME",
    "GIT_COMMITTER_EMAIL",
)
_SCRIPT_SEGMENT_RE = re.compile(r"(?:&&|\|\||[;|])")


def build_terminal_env() -> dict[str, str]:
    """Return an allowlisted subprocess environment free of host secrets (BB-356)."""
    env: dict[str, str] = {}
    for key in _TERMINAL_ENV_ALLOWLIST:
        value = read_env(key)
        if value:
            env[key] = value
    return env


def _match_blocked_pattern(script: str, blocked_commands: tuple[str, ...]) -> str | None:
    """Return the first blocked command pattern matched in *script*, or ``None``."""
    if not blocked_commands:
        return None
    joined = (
        script.replace("\\\r\n", " ").replace("\\\n", " ").replace("`\r\n", " ").replace("`\n", " ")
    )
    for raw_line in joined.splitlines():
        stripped = raw_line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        for segment in _SCRIPT_SEGMENT_RE.split(stripped):
            tokens = [tok.strip("\"'") for tok in segment.lower().split() if tok.strip("\"'")]
            if not tokens:
                continue
            for pattern in blocked_commands:
                pat_tokens = pattern.lower().split()
                if not pat_tokens:
                    continue
                if len(pat_tokens) > 1 and all(t in tokens for t in pat_tokens):
                    return pattern
                if len(pat_tokens) == 1 and pat_tokens[0] in tokens:
                    return pattern
    return None


def check_shell_script(gate: PathGate, script: str, cwd: str) -> str | None:
    """Validate ``cwd`` and ``blocked_commands`` for ``run_shell_script`` (BB-356)."""
    shell = "powershell" if os.name == "nt" else "bash"
    _, cwd_err = _check_cwd(gate, shell, cwd.strip())
    if cwd_err is not None:
        return cwd_err

    blocked: tuple[str, ...] = getattr(gate, "blocked_commands", ())
    matched = _match_blocked_pattern(script, blocked)
    if matched is not None:
        return (
            f"Permission Denied: '{matched}' is a blocked command pattern. "
            "This restriction is in place for your safety."
        )
    return None


def check_terminal_paths(gate: PathGate, command: str, cwd: str) -> str | None:
    """Resolve and permission-check ``cwd`` and command path operands against *gate*.

    ``PermissionGate.check_command`` resolves tokens against the process working
    directory, not the ``cwd`` passed to ``run_terminal_command``, and only checks
    ``blocked_paths``. This helper validates ``cwd`` first and enforces full
    ``check_path`` tier rules for filesystem, ``git``, and path-taking commands.

    Returns:
        A ``"Permission Denied: ..."`` message if any target is disallowed, or
        ``None`` when all checked paths are permitted.
    """
    argv = command_words(command) or command.split()
    stem = PurePath(program_name(argv[0])).stem if argv else ""
    effective_cwd, cwd_err = _check_cwd(gate, stem, cwd)
    if cwd_err is not None or effective_cwd is None:
        return cwd_err
    if not argv:
        return None
    try:
        return _check_command_paths(gate, stem, argv, effective_cwd)
    except NativeCommandError as exc:
        return f"Error: {exc}"
    except (OSError, RuntimeError, ValueError) as exc:
        return f"Error: Hachi can't check the paths of this command: {exc}"
