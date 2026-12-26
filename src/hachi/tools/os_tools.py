"""Operating system tools.

This module lets Hachi read files, write files, and execute raw terminal commands.
These functions are bound to Anthropic-compatible JSON schemas so the ToolRegistry can
register them directly.

All tool functions are gated by the PermissionGate. If a gate is provided during registration,
every call is checked against the user's device-permissions.og before execution.
If no gate is provided, tools run unrestricted (used only during internal boot operations).
"""

import contextlib
import os
import shutil
import tempfile
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any

from hachi.core.agent import ToolRegistry, take_time
from hachi.core.errors import HachiError
from hachi.core.llm import repair_text
from hachi.core.security import (
    InteractivePermissionGate,
    PermissionGate,
    ToolAccess,
    command_words,
    run_contained,
)
from hachi.core.storage import CheckpointManager, FileBusyError, answer_if_busy, hold_files
from hachi.tools._file_editing import (
    EDIT_FILE_SCHEMA,
    EditError,
    RepeatedPassages,
    describe_edit,
)
from hachi.tools._file_labels import label_terminal_output
from hachi.tools._file_reading import (
    READ_FILE_SCHEMA,
    find_refusal,
    is_utf_8,
    read_labeled_file,
    read_text,
    take_part,
)
from hachi.tools._folder_commands import format_listing, run_moves, run_native
from hachi.tools._native_commands import (
    NativeCommandError,
    explain_missing_program,
    find_mistake,
    is_native,
    program_name,
    resolve_operand,
)
from hachi.tools._terminal_path_guard import build_terminal_env
from hachi.tools._text_formats import find_format_problem
from hachi.tools._undo import undo_change

_HOME_ALIAS_NAMES = {"desktop", "downloads", "documents"}
_SHOWN_NAME_CHARS = 80
_TOO_LARGE_TO_WRITE = (
    "Permission Denied: Content exceeds configured max_file_size_mb. "
    "Split the file or increase the limit in device-permissions.og."
)


class UnusableNameError(HachiError):
    """No file or folder can have the name that a tool call gives."""

    def __init__(self, name: str, reason: object) -> None:
        shown = name if len(name) <= _SHOWN_NAME_CHARS else f"{name[:_SHOWN_NAME_CHARS]}..."
        super().__init__(
            f"{shown!r} can't be used as a name: {reason}", code="tools.name", http_status=422
        )


def _normalize_user_path(raw_path: str) -> Path:
    """Resolve paths with friendly aliases like 'Desktop' to user home folders.

    Raises:
        UnusableNameError: If the operating system can't use the path.
    """
    try:
        target = _find_place(raw_path)
        # Those three are for the caller to find out, after its permission check.
        with contextlib.suppress(FileNotFoundError, NotADirectoryError, PermissionError):
            os.lstat(target)
    except (OSError, RuntimeError, ValueError) as exc:
        raise UnusableNameError(raw_path, exc) from exc
    return target


def _find_place(raw_path: str) -> Path:
    raw = raw_path.strip()
    if not raw:
        return Path(raw_path).resolve()

    if raw.startswith("~"):
        return Path(raw).expanduser().resolve()

    candidate = Path(raw)
    if candidate.is_absolute():
        return candidate.resolve()

    parts = [part for part in candidate.parts if part and part != "."]
    if parts and parts[0].lower() in _HOME_ALIAS_NAMES:
        home_candidate = Path.home().joinpath(*parts)
        cwd_candidate = Path.cwd().joinpath(*parts)
        if home_candidate.exists() or not cwd_candidate.exists():
            return home_candidate.resolve()

    return candidate.resolve()


# ==========================================
# Raw Tool Implementations (Ungated)
# ==========================================
# These are the actual executors. They contain no permission logic.
# They can be called directly by internal boot code that needs
# unrestricted access (e.g., reading config files during startup).


def _raw_read_file(path: str, offset: int | None = None, limit: int | None = None) -> str:
    """Read the contents of a local file."""
    try:
        target = _normalize_user_path(path)
        if not target.exists():
            return f"Error: File '{target}' does not exist."
        if target.is_dir():
            return format_listing(target)
        if not target.is_file():
            return f"Error: '{target}' is not a regular file."

        return take_part(read_text(target), offset, limit)
    except Exception as e:
        return f"Error reading file: {str(e)}"


def _raw_write_file(path: str, content: str) -> str:
    """Write string content to a local file, creating parent directories if necessary."""
    try:
        target = _normalize_user_path(path)
        if target.exists() and not target.is_file():
            return f"Error: '{target}' is not a regular file."
        if problem := find_format_problem(target):
            return f"Error: {problem}"
        target.parent.mkdir(parents=True, exist_ok=True)
        is_converted = target.is_file() and not is_utf_8(target)

        with open(target, "w", encoding="utf-8") as f:
            f.write(content)
        note = " It had another encoding before, and is saved as UTF-8 now." if is_converted else ""
        count = content.count("\n") + (content[-1:] not in {"", "\n"})
        size = f"{len(content)} characters in {count} {'line' if count == 1 else 'lines'}"
        return f"Successfully wrote {size} to '{target}'.{note}"
    except Exception as e:
        return f"Error writing file: {str(e)}"


def _raw_run_terminal_command(
    command: str, cwd: str = ".", timeout: float = 120, env: Mapping[str, str] | None = None
) -> str:
    """Execute a single command (argv-style) and return its stdout and stderr."""
    try:
        target_cwd = Path(cwd).resolve()
        if not target_cwd.exists() or not target_cwd.is_dir():
            return f"Error: Working directory '{target_cwd}' is invalid."

        mistake = find_mistake(command)
        if mistake is not None:
            return f"Error: {mistake}"
        argv = command_words(command)
        executable = program_name(argv[0])
        if is_native(executable):
            return run_native(executable, argv[1:], target_cwd)

        if executable in {"pwd", "cd"}:
            if executable == "cd" and resolve_operand("/".join(argv[1:]), target_cwd) != target_cwd:
                return (
                    "Error: cd changes nothing, because each command starts in its own folder. "
                    f"Give the folder as cwd instead: {argv[1]}"
                )
            return f"--- STDOUT ---\n{target_cwd}\n\nExit Code: 0"

        if executable == "echo":
            text = " ".join(argv[1:])
            return f"--- STDOUT ---\n{text}\n\nExit Code: 0"

        if executable in {"which", "where"}:
            if len(argv) < 2:
                return "Error: which/where requires a command name."
            found = [shutil.which(name) or f"{name}: not found" for name in argv[1:]]
            is_there = all(shutil.which(name) for name in argv[1:])
            return f"--- STDOUT ---\n{chr(10).join(found)}\n\nExit Code: {0 if is_there else 1}"

        result = run_contained(
            argv, cwd=target_cwd, timeout=timeout, env=env or build_terminal_env()
        )
        if result.timed_out:
            return f"Error: Command timed out after {timeout:.0f} seconds."

        output = []
        if result.stdout:
            output.append(f"--- STDOUT ---\n{result.stdout.strip()}")
        if result.stderr:
            output.append(f"--- STDERR ---\n{result.stderr.strip()}")

        if not output:
            output.append("Command executed successfully with no output.")

        output.append(f"\nExit Code: {result.returncode}")
        return "\n".join(output)

    except NativeCommandError as e:
        return f"Error: {e}"
    except FileNotFoundError as e:
        return f"Error: {explain_missing_program(str(e.filename), target_cwd)}"
    except Exception as e:
        return f"Error executing command: {str(e)}"


def _raw_run_shell_script(script: str, cwd: str = ".", timeout: float = 120) -> str:
    """Execute a multi-line shell script via PowerShell (Windows) or bash (Linux/Mac)."""
    try:
        target_cwd = Path(cwd).resolve()
        if not target_cwd.exists() or not target_cwd.is_dir():
            return f"Error: Working directory '{target_cwd}' is invalid."

        if not script.strip():
            return "Error: Empty script is not allowed."

        suffix = ".ps1" if os.name == "nt" else ".sh"
        with tempfile.NamedTemporaryFile(
            mode="w", suffix=suffix, delete=False, encoding="utf-8"
        ) as f:
            f.write(script)
            script_path = Path(f.name)

        try:
            if os.name == "nt":
                argv = [
                    "powershell.exe",
                    "-NonInteractive",
                    "-ExecutionPolicy",
                    "Bypass",
                    "-File",
                    str(script_path),
                ]
            else:
                argv = ["bash", str(script_path)]

            result = run_contained(argv, cwd=target_cwd, timeout=timeout, env=build_terminal_env())
            if result.timed_out:
                return f"Error: Script timed out after {timeout:.0f} seconds."

            output = []
            if result.stdout:
                output.append(f"--- STDOUT ---\n{result.stdout.strip()}")
            if result.stderr:
                output.append(f"--- STDERR ---\n{result.stderr.strip()}")
            if not output:
                output.append("Script executed successfully with no output.")
            output.append(f"\nExit Code: {result.returncode}")
            return "\n".join(output)
        finally:
            script_path.unlink(missing_ok=True)

    except Exception as e:
        return f"Error executing script: {str(e)}"


# ==========================================
# Gated Tool Factories
# ==========================================
# Each factory takes the PermissionGate and returns a guarded version
# of the raw tool. The gate checks happen BEFORE execution. If denied,
# the raw function is never called.


def _make_guarded_read_file(gate: Any) -> Callable[..., str]:
    """Create a permission-gated read_file tool."""

    def guarded_read_file(path: str, offset: int | None = None, limit: int | None = None) -> str:
        try:
            normalized = _normalize_user_path(path)
        except UnusableNameError as exc:
            return f"Error: {exc}"
        if (refusal := find_refusal(gate, normalized)) is not None:
            return refusal
        if normalized.is_file():
            return read_labeled_file(normalized, offset, limit)
        return _raw_read_file(str(normalized))

    return guarded_read_file


def _make_guarded_write_file(gate: Any, checkpoints: Any = None) -> Callable[..., str]:
    """Create a permission-gated write_file tool (snapshots before overwriting)."""

    @answer_if_busy
    def guarded_write_file(path: str, content: str) -> str:
        try:
            normalized = _normalize_user_path(path)
        except UnusableNameError as exc:
            return f"Error: {exc}"
        content = repair_text(content)
        if (refusal := find_write_refusal(gate, normalized)) is not None:
            return refusal
        if len(content.encode("utf-8")) > gate.max_file_size_bytes:
            return _TOO_LARGE_TO_WRITE
        with hold_files(normalized):
            failure = take_snapshot(checkpoints, normalized, "write_file")
            return failure or _raw_write_file(str(normalized), content)

    return guarded_write_file


def find_write_refusal(
    gate: PermissionGate | InteractivePermissionGate, target: Path
) -> str | None:
    """Return why no text may be written to *target*, or None if it may."""
    result = gate.check_path(str(target), "write")
    if not result.allowed:
        return f"Permission Denied: {result.reason}"
    if target.exists() and not target.is_file():
        return f"Error: '{target}' is not a regular file."
    problem = find_format_problem(target)
    return f"Error: {problem}" if problem else None


def take_snapshot(checkpoints: CheckpointManager | None, path: Path, label: str) -> str | None:
    """Keep the file as it is before a tool changes it, or return why that failed.

    A failed checkpoint must NOT be silently ignored. If we cannot take a snapshot, we refuse
    the destructive write so that rollback remains possible. Only skip the snapshot when
    checkpoints is None (not registered).
    """
    if checkpoints is None:
        return None
    try:
        checkpoints.snapshot(path, label=label)
    except Exception as exc:
        return (
            f"Write aborted: Could not create a rollback checkpoint for '{path}': "
            f"{exc}. The file has NOT been modified. "
            "Resolve the checkpoint storage issue and retry."
        )
    return None


def _make_edit_file(
    gate: PermissionGate | InteractivePermissionGate | None, checkpoints: CheckpointManager | None
) -> Callable[..., str]:
    """Create an edit_file tool with the checks of write_file, or without them if no gate is given.

    Its answers never quote the file, because they don't count as text from outside.
    """
    repeated = RepeatedPassages()

    def edit_file(path: str, old_text: str, new_text: str, *, replace_all: object = False) -> str:
        try:
            target = _normalize_user_path(path)
            verdict = gate.check_path(str(target), "write") if gate else None
            if verdict is not None and not verdict.allowed:
                return f"Permission Denied: {verdict.reason}"
            with hold_files(target):
                if not target.is_file():
                    what = "is not a regular file" if target.exists() else "does not exist"
                    return f"Error: '{target}' {what}."
                everywhere = str(replace_all).lower() == "true"  # A model may send it as text.
                text, places = repeated.replace(
                    target, repair_text(old_text), repair_text(new_text), everywhere=everywhere
                )
                data = text.encode("utf-8")
                if gate and len(data) > gate.max_file_size_bytes:
                    return _TOO_LARGE_TO_WRITE
                failure = take_snapshot(checkpoints, target, "edit_file")
                if failure is None:
                    target.write_bytes(data)
        except (UnusableNameError, EditError, FileBusyError) as exc:
            return f"Error: {exc}"
        except OSError as exc:
            return f"Error editing file: {exc}"
        return failure or f"{describe_edit(old_text, new_text, places)} in '{target}'."

    return edit_file


def _make_rollback_changes(
    checkpoints: CheckpointManager, access: ToolAccess
) -> Callable[..., str]:
    """Create the rollback tool that undoes the most recent file change."""

    def rollback_changes(path: str = "") -> str:
        try:
            target = _normalize_user_path(path) if path.strip() else None
        except UnusableNameError as exc:
            return f"Error: {exc}"
        return undo_change(checkpoints, access, target)

    return rollback_changes


ROLLBACK_CHANGES_SCHEMA = {
    "name": "rollback_changes",
    "description": (
        "Undo the most recent file change you made (restores the previous version, or removes "
        "a file you just created). Optionally pass a specific file path to undo its last change."
    ),
    "input_schema": {
        "type": "object",
        "properties": {
            "path": {
                "type": "string",
                "description": "Optional file path to roll back. Omit to undo the last change.",
            }
        },
        "required": [],
    },
}


def _command_folder(gate: PermissionGate | InteractivePermissionGate, cwd: str) -> str:
    """Return the folder that a call names, or the gate's folder for commands if it names none.

    The result has no links and no ``..`` in it. So the checks, the request for approval, and
    the command all mean the same folder (BB-500).

    Raises:
        UnusableNameError: If the operating system can't use the name.
    """
    if cwd.strip().startswith(("\\\\", "//")):
        return cwd.strip()  # The gate refuses a network folder before anything contacts it.
    default = gate.command_folder()
    try:
        # A name can end in a space. A space that belongs to no name is a slip.
        named = [Path(name).expanduser() for name in dict.fromkeys((cwd, cwd.strip()))]
        places = [place for name in named for place in (default / name, name)]
        return str(next((place for place in places if place.is_dir()), named[-1]).resolve())
    except (OSError, RuntimeError, ValueError) as exc:
        raise UnusableNameError(cwd, exc) from exc


def _make_guarded_run_terminal(gate: Any) -> Callable[..., str]:
    """Create a permission-gated run_terminal_command tool."""
    from hachi.tools._terminal_approval import review_terminal_command

    def guarded_run_terminal(command: str, cwd: str = ".") -> str:
        # Before a person is asked about a command that can't run.
        mistake = find_mistake(command)
        if mistake is not None:
            return f"Error: {mistake}"
        try:
            cwd = _command_folder(gate, cwd)
        except UnusableNameError as exc:
            return f"Error: {exc}"
        verdict = review_terminal_command(gate, command, cwd)
        if verdict.denial is not None:
            return verdict.denial
        if verdict.moves:
            return run_moves(verdict.moves)

        output = _raw_run_terminal_command(
            command, cwd, timeout=take_time(gate.terminal_timeout), env=verdict.environment
        )
        return label_terminal_output(output, command)

    return guarded_run_terminal


def _make_guarded_run_shell_script(gate: Any) -> Callable[..., str]:
    """Create a permission-gated run_shell_script tool."""
    from hachi.tools._terminal_approval import shell_script_denial

    def guarded_run_shell_script(script: str, cwd: str = ".") -> str:
        try:
            cwd = _command_folder(gate, cwd)
        except UnusableNameError as exc:
            return f"Error: {exc}"
        # Gate on the shell interpreter name: if the user can run powershell/bash,
        # they can run a script through it.
        shell = "powershell" if os.name == "nt" else "bash"
        denied = shell_script_denial(gate, shell, script, cwd)
        if denied is not None:
            return denied
        output = _raw_run_shell_script(script, cwd, timeout=take_time(gate.terminal_timeout))
        return label_terminal_output(output)

    return guarded_run_shell_script


# ==========================================
# JSON Schemas
# ==========================================

WRITE_FILE_SCHEMA = {
    "name": "write_file",
    "description": "Write string content to a local file. Will overwrite the file if it already "
    "exists, and will create parent directories if needed. It can't make .docx, .pdf, or .xlsx "
    "files, so write .html or .csv instead.",
    "input_schema": {
        "type": "object",
        "properties": {
            "path": {
                "type": "string",
                "description": "The absolute or relative path where the file should be written.",
            },
            "content": {
                "type": "string",
                "description": "The string content to write into the file.",
            },
        },
        "required": ["path", "content"],
    },
}

RUN_TERMINAL_COMMAND_SCHEMA = {
    "name": "run_terminal_command",
    "description": (
        "Execute a single command with arguments (no shell operators). Use this to run "
        "a specific executable with known args (e.g. `git status`, `python script.py`). "
        "For multi-step scripts, piping, redirection, or `&&` chaining, use run_shell_script."
    ),
    "input_schema": {
        "type": "object",
        "properties": {
            "command": {"type": "string", "description": "The command to execute."},
            "cwd": {
                "type": "string",
                "description": "The working directory where the command should be run. "
                "Defaults to the folder that your device permissions name.",
            },
        },
        "required": ["command"],
    },
}

RUN_SHELL_SCRIPT_SCHEMA = {
    "name": "run_shell_script",
    "description": (
        "Execute a shell script with full shell capabilities: piping (`|`), redirection (`>`), "
        "conditionals (`if`/`&&`/`||`), loops, and multi-line logic. "
        "On Windows runs via PowerShell; on Linux/Mac via bash. "
        "IMPORTANT: This tool is only available when the shell interpreter "
        "('powershell' on Windows, 'bash' on Linux/Mac) is explicitly listed in the "
        "terminal allowed_commands in device-permissions.og. At the 'sandbox' and 'guided' "
        "permission tiers the shell interpreter is blocked, so this tool will be denied. "
        "It is available at the 'unrestricted' tier or when the user has explicitly "
        "allowlisted the shell in their configuration. "
        "For pure Python computation use python_sandbox instead."
    ),
    "input_schema": {
        "type": "object",
        "properties": {
            "script": {
                "type": "string",
                "description": "The shell script to execute (multi-line supported).",
            },
            "cwd": {
                "type": "string",
                "description": "Working directory for the script. Defaults to '.'.",
            },
        },
        "required": ["script"],
    },
}

# ==========================================
# Registration Helper
# ==========================================


def register_os_tools(
    registry: ToolRegistry, gate: Any | None = None, checkpoints: Any = None
) -> None:
    """Mount all OS tools onto the provided ToolRegistry.

    If a PermissionGate is provided, all tools are wrapped with permission checks.
    If not, raw (unrestricted) tools are registered (used only for internal testing).

    Args:
        registry: The tool registry to register into.
        gate: Optional PermissionGate loaded from device-permissions.og.
        checkpoints: Optional checkpoint store. If given, write_file and edit_file snapshot
            files before changing them and the rollback_changes tool is registered.
    """
    if gate:
        registry.register(READ_FILE_SCHEMA, _make_guarded_read_file(gate))
        registry.register(WRITE_FILE_SCHEMA, _make_guarded_write_file(gate, checkpoints))
        registry.register(RUN_TERMINAL_COMMAND_SCHEMA, _make_guarded_run_terminal(gate))
        registry.register(RUN_SHELL_SCRIPT_SCHEMA, _make_guarded_run_shell_script(gate))
    else:
        registry.register(READ_FILE_SCHEMA, _raw_read_file)
        registry.register(WRITE_FILE_SCHEMA, _raw_write_file)
        registry.register(RUN_TERMINAL_COMMAND_SCHEMA, _raw_run_terminal_command)
        registry.register(RUN_SHELL_SCRIPT_SCHEMA, _raw_run_shell_script)

    registry.register(EDIT_FILE_SCHEMA, _make_edit_file(gate, checkpoints))
    if checkpoints is not None:
        registry.register(
            ROLLBACK_CHANGES_SCHEMA, _make_rollback_changes(checkpoints, registry.access)
        )
