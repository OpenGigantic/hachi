"""Label file content as untrusted data before the model sees it.

A file can hold text that somebody else wrote, just like a web page. Every file gets the
label, including instruction files such as a project's AGENTS.md, because its name doesn't
say who wrote it. Skills and the system prompt don't come through here.
"""

from __future__ import annotations

from pathlib import Path

from hachi.core.security import guard_untrusted

# The commands that the terminal tool runs itself, except the one that prints files.
# Their output is only paths and the agent's own words.
_COMMANDS_WITHOUT_FILE_CONTENT = frozenset(
    {"pwd", "cd", "ls", "dir", "mkdir", "md", "rmdir", "rd", "rm", "del", "erase", "cp", "copy"}
    | {"mv", "move", "touch", "echo", "which", "where"}
)
_EXIT_CODE = "\nExit Code: "


def label_file_text(text: str, name: str) -> str:
    """Label text that was read or extracted from the file called *name*."""
    # A file name can hold a line break, which would let it add lines above the label.
    source = " ".join(f"file:{name}".split())
    return guard_untrusted(text, source=source)[0]


def read_labeled_file(path: Path) -> str:
    """Return the labeled text of the file at *path*, or the error that reading it gave."""
    try:
        content = path.read_text(encoding="utf-8")
    except (OSError, UnicodeError) as exc:
        return f"Error reading file: {exc}"
    return label_file_text(content, path.name)


def label_terminal_output(output: str, command: str = "") -> str:
    """Label what a command or a script printed, because it can print a file.

    Args:
        output: The result of the terminal tool, which ends with the exit code unless the
            tool itself failed.
        command: The command line, or empty for a script.
    """
    printed, exit_line, code = output.rpartition(_EXIT_CODE)
    program = Path(command.partition(" ")[0].strip("\"'")).name.lower().removesuffix(".exe")
    if not printed.startswith("--- STD") or program in _COMMANDS_WITHOUT_FILE_CONTENT:
        return output
    labeled, _ = guard_untrusted(printed.removesuffix("\n"), source="terminal output")
    return f"{labeled}\n{exit_line}{code}"
