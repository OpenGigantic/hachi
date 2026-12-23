"""Filesystem path permission checks for allowlisted terminal commands."""

from __future__ import annotations

import os
from pathlib import Path, PurePath
from typing import Protocol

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
    | frozenset({"git", "code", "open", "xdg-open", "explorer", "start", "notepad"})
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
_GIT_SUBCMD_VALUE_FLAGS: frozenset[str] = frozenset(
    {"-L", "-S", "-G", "-e", "-n", "--max-count", "--since", "--until", "--author", "--grep"}
)
_URL_PREFIXES: tuple[str, ...] = ("http://", "https://", "ssh://", "git://")

# Flags whose immediately following token is a non-path parameter value.
_VALUE_FLAGS: dict[str, frozenset[str]] = {
    "head": frozenset({"-n", "-c", "--lines", "--bytes"}),
    "tail": frozenset({"-n", "-c", "--lines", "--bytes"}),
    "find": frozenset(
        {
            "-name",
            "-iname",
            "-path",
            "-ipath",
            "-regex",
            "-type",
            "-maxdepth",
            "-mindepth",
            "-size",
            "-mtime",
            "-user",
            "-group",
            "-perm",
        }
    ),
    "tree": frozenset({"-L", "-P", "-I"}),
}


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


def _path_operands(stem: str, args: list[str]) -> list[str]:
    """Return the words that *stem* can read as paths, exactly as they are written.

    An option that can hold a path counts as well (BB-488).
    """
    if is_native(stem):
        return list(read_native_call(stem, args).operands)
    value_flags = _VALUE_FLAGS.get(stem, frozenset())
    paths: list[str] = []
    is_value = False
    for index, word in enumerate(args):
        if is_value:
            is_value = False
        elif word == "--":
            return [*paths, *args[index + 1 :]]
        else:
            is_value = word in value_flags
            paths.extend(path_candidates(word))
    return paths


def _resolve_against(token: str, effective_cwd: Path) -> Path:
    return (effective_cwd / token).resolve()


def _looks_like_path(token: str, effective_cwd: Path) -> bool:
    if token.startswith(_URL_PREFIXES):
        return False
    if token in {".", ".."} or token.startswith(("~", "/", "\\", "./", "../", ".\\", "..\\")):
        return True
    if "/" in token or "\\" in token:
        return True
    try:
        return os.path.lexists(effective_cwd / token)
    except (OSError, ValueError):
        return False


def _check_all(gate: PathGate, targets: list[Path], operation: str) -> str | None:
    for target in targets:
        decision = gate.check_path(str(target), operation)
        if not decision.allowed:
            return f"Permission Denied: {decision.reason}"
    return None


def _check_copy_or_move(
    gate: PathGate, args: list[str], effective_cwd: Path, *, is_move: bool
) -> str | None:
    if len(args) < 2:
        return None
    srcs = [_resolve_against(tok, effective_cwd) for tok in args[:-1]]
    dst = _resolve_against(args[-1], effective_cwd)
    denied = _check_all(gate, [dst], "write")
    if denied is None and is_move:
        return _check_removals(gate, args[:-1], effective_cwd)
    return denied or _check_all(gate, srcs, "read")


def _check_removals(gate: PathGate, args: list[str], effective_cwd: Path) -> str | None:
    """Check entries that will leave their folder.

    Removing or moving a link changes the folder that the link is in, wherever it points to.
    """
    entries = [locate_entry(tok, effective_cwd) for tok in args]
    folders = [entry.parent for entry in entries if entry.is_symlink()]
    return _check_all(gate, [*folders, *entries], "delete")


def _check_transfers(
    gate: PathGate, stem: str, words: list[str], effective_cwd: Path
) -> str | None:
    """Check the named paths of a copy or a move, and then each entry that it would create."""
    args = _path_operands(stem, words)
    denied = _check_copy_or_move(gate, args, effective_cwd, is_move=stem in _MOVE_STEMS)
    if denied is not None or not is_native(stem):
        return denied
    try:
        transfers = plan_transfers(stem, words, effective_cwd)
    except NativeCommandError:
        return None  # Nothing will be copied or moved, and the command's result says why.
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


def _extract_git_operands(sub_args: list[str]) -> tuple[list[tuple[str, str]], list[str]]:
    """Return ``(flag_value_pairs, positional_tokens)`` for a git subcommand."""
    skip_next = False
    flag_values: list[tuple[str, str]] = []
    positionals: list[str] = []
    for tok in sub_args:
        if not tok:
            continue
        if skip_next:
            skip_next = False
            continue
        if tok == "--":
            continue
        if tok.startswith("-"):
            if tok in _GIT_SUBCMD_VALUE_FLAGS:
                skip_next = True
            flag_values.extend((tok, value) for value in path_candidates(tok))
            continue
        positionals.append(tok)
    return flag_values, positionals


def _check_git_operands(
    gate: PathGate, subcommand: str, sub_args: list[str], git_cwd: Path, op: str
) -> str | None:
    flag_values, positionals = _extract_git_operands(sub_args)
    for tok, val in flag_values:
        if val and _looks_like_path(val, git_cwd):
            target_op = "write" if tok.startswith("--output=") else op
            denied = _check_all(gate, [_resolve_against(val, git_cwd)], target_op)
            if denied is not None:
                return denied

    if subcommand in {"init", "clone"} and positionals:
        dest = positionals[-1] if not positionals[-1].startswith(_URL_PREFIXES) else None
        if dest is not None:
            return _check_all(gate, [_resolve_against(dest, git_cwd)], "write")

    for tok in positionals:
        if not (tok == os.devnull and op == "read") and _looks_like_path(tok, git_cwd):
            denied = _check_all(gate, [_resolve_against(tok, git_cwd)], op)
            if denied is not None:
                return denied
    return None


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
    skip_code_arg = False
    for tok in args:
        if not tok:
            continue
        if skip_code_arg:
            skip_code_arg = False
            continue
        if stem in _CODE_EXEC_STEMS and tok in {"-c", "-e", "--eval"}:
            skip_code_arg = True
            continue
        named = [word for word in path_candidates(tok) if _looks_like_path(word, effective_cwd)]
        denied = _check_all(gate, [_resolve_against(word, effective_cwd) for word in named], "read")
        if denied is not None:
            return denied
    return None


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
    args = _path_operands(stem, argv[1:])
    if stem in _LIST_STEMS:
        targets = (
            [_resolve_against(tok, effective_cwd) for tok in args] if args else [effective_cwd]
        )
        return _check_all(gate, targets, "list")
    if stem in _REMOVE_STEMS:
        return _check_removals(gate, args, effective_cwd)
    for stems, op in ((_READ_STEMS, "read"), (_WRITE_STEMS, "write")):
        if stem in stems:
            return _check_all(gate, [_resolve_against(tok, effective_cwd) for tok in args], op)
    return _check_generic_path_args(gate, stem, argv[1:], effective_cwd)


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
    effective_cwd, cwd_err = _check_cwd(gate, stem, cwd.strip())
    if cwd_err is not None or effective_cwd is None:
        return cwd_err
    if not argv:
        return None
    try:
        return _check_command_paths(gate, stem, argv, effective_cwd)
    except NativeCommandError as exc:
        return f"Error: {exc}"
