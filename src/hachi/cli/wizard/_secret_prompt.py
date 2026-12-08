"""Masked API-key entry that keeps the terminal out of its password mode (BB-178)."""

from __future__ import annotations

from typing import IO

from rich.console import Console
from rich.prompt import Prompt

from hachi.cli.wizard import _menu

_BACKSPACE_KEYS = frozenset({"\x7f", "\b"})


def ask_secret(console: Console, prompt: str, *, interactive: bool | None = None) -> str:
    """Ask for a secret, echoing one `*` per character, and return what was typed.

    On a POSIX terminal the reader puts the TTY in cbreak mode itself instead of
    calling `getpass`, whose echo-off canonical mode makes macOS Terminal draw
    its key cursor and handle pastes unreliably.
    Without a terminal, or on Windows, it asks through a hidden `Prompt.ask`.

    Args:
        console: The console the prompt and the mask are written to.
        prompt: The prompt text, with Rich markup.
        interactive: Whether to read keys from the terminal; `None` detects it.

    Returns:
        The typed text, or an empty string when the user pressed Enter alone.

    Raises:
        KeyboardInterrupt: The user pressed Ctrl+C.
    """
    use_keys = _menu._supports_arrow_nav() if interactive is None else interactive
    if use_keys:
        fd = _menu._stdin_fd()
        with _menu._menu_mode(fd) as applied:
            if applied:
                console.print(f"{prompt}: ", end="")
                return _read_masked(fd, console.file)
    return Prompt.ask(prompt, password=True, default="", console=console)


def _read_masked(fd: int, out: IO[str]) -> str:
    """Read keys from *fd* until Enter, echoing `*` for each kept character.

    Escape sequences, including the bracketed-paste markers around a paste,
    arrive as one key from `_read_key` and are dropped.
    The prompt line ends with a newline however the read ends, Ctrl+C included.
    """
    chars: list[str] = []
    try:
        while True:
            key = _menu._read_key(fd)
            if key == "ctrl_c":
                raise KeyboardInterrupt
            if key == "enter":
                return "".join(chars)
            if key in _BACKSPACE_KEYS:
                if chars:
                    chars.pop()
                    out.write("\b \b")
            elif len(key) == 1 and key.isprintable():
                chars.append(key)
                out.write("*")
            out.flush()
    finally:
        out.write("\n")
        out.flush()
