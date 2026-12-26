"""The inline terminal menu: arrow keys on a terminal, numbered prompts otherwise."""

from __future__ import annotations

import contextlib
import os
import select
import shutil
import sys
import time
from collections.abc import Iterator
from dataclasses import dataclass

from rich.console import Console
from rich.prompt import Prompt

from hachi.cli.wizard._screen import ACCENT
from hachi.core.config import read_env

_HIDE_CURSOR = "\033[?25l"
_SHOW_CURSOR = "\033[?25h"
_ACCENT_ON = "\033[1;38;2;{};{};{}m".format(*bytes.fromhex(ACCENT[1:]))
_MORE = "__more__"
_KEY_HINT = "  \033[2m↑↓ move   enter select   ctrl+c quit\033[0m"


@dataclass(frozen=True)
class SelectOption:
    """One selectable row in an inline menu."""

    value: str
    label: str
    description: str = ""
    badge: str = ""
    less_common: bool = False
    """Whether an arrow-key menu keeps this row behind "More…" until asked."""
    group: str = ""
    """The heading an arrow-key menu shows this row under. Rows of a group are adjacent."""


def _supports_arrow_nav() -> bool:
    """Return True when stdin/stdout look like an interactive terminal supporting raw keys."""
    if read_env("TERM", "").lower() == "dumb":
        return False
    if read_env("HACHI_SIMPLE_PROMPTS", "").strip().lower() in {"1", "true", "yes"}:
        return False
    try:
        return bool(sys.stdin.isatty() and sys.stdout.isatty())
    except Exception:
        return False


def _stdin_fd() -> int:
    """File descriptor the menu reads raw keystrokes from."""
    return sys.stdin.fileno()


@contextlib.contextmanager
def _menu_mode(fd: int) -> Iterator[bool]:
    r"""Put the terminal in cbreak mode ONCE for a whole menu, then restore it.

    Entering raw mode around each individual keypress breaks input twice over.
    ``tty.setraw`` defaults to ``TCSAFLUSH``, so every call *discards* whatever
    has already been typed: a key pressed while the menu redraws is silently
    dropped, and holding an arrow key loses presses. Meanwhile, in the cooked
    window between keys, the tty echoes those bytes as literal ``^[[B`` noise
    into the scrollback.

    ``setcbreak`` keeps output post-processing (a plain ``\n`` still returns the
    cursor) while turning off line buffering and echo, so queued keystrokes
    survive and nothing is echoed back.

    ``TCSANOW`` is deliberate. ``TCSAFLUSH`` discards the keystrokes, and
    ``TCSADRAIN`` (the conventional choice) *blocks* until
    the terminal's output queue drains, which never happens if the reading side
    is not consuming (a test pty, or a terminal paused with Ctrl+S). ``TCSANOW``
    preserves pending input and cannot block.

    Yields ``True`` when the mode was applied, and ``False`` when the fd is not a
    tty; the caller then falls back to clean numbered prompts.
    """
    if sys.platform == "win32":
        yield False
        return

    import termios
    import tty

    try:
        # tty.setcbreak returns the old settings only on Python 3.12 and later (BB-129).
        saved = termios.tcgetattr(fd)
        tty.setcbreak(fd, termios.TCSANOW)
    except (OSError, termios.error):
        yield False
        return
    try:
        yield True
    finally:
        try:
            termios.tcsetattr(fd, termios.TCSANOW, saved)
        except (OSError, termios.error):
            pass


def _read_escape_tail(fd: int, timeout: float = 0.05) -> str:
    """Read the body of an escape sequence, or '' for a bare Escape press.

    Unconditionally reading two more bytes after ESC blocked forever when the
    user pressed Escape alone, which made the menu look frozen. Reading exactly
    two bytes is also wrong for longer sequences (``ESC [ 1 ; 5 A`` for
    Ctrl+arrow): the leftovers would be decoded as ordinary keypresses. So consume
    a whole CSI (``ESC [`` … final) or SS3 (``ESC O`` final) sequence, bounded by
    a short deadline so a lone Escape returns promptly. Bytes that are already
    there are read after the deadline, too: a busy computer can let the program
    wait for longer than that (BB-982).
    """
    buf = b""
    deadline = time.monotonic() + timeout
    while True:
        remaining = max(0.0, deadline - time.monotonic())
        try:
            ready, _, _ = select.select([fd], [], [], remaining)
        except (OSError, ValueError):
            break
        if not ready:
            break
        try:
            chunk = os.read(fd, 1)
        except OSError:
            break
        if not chunk:
            break
        buf += chunk
        if len(buf) == 1:
            if buf not in (b"[", b"O"):
                break  # ESC followed by a plain character (Alt+key)
            continue
        if 0x40 <= buf[-1] <= 0x7E:
            break  # CSI/SS3 final byte terminates the sequence
    return buf.decode("utf-8", "replace")


def _read_key(fd: int) -> str:
    """Read one logical keypress: 'up', 'down', 'enter', 'esc', 'ctrl_c', or char.

    Expects ``fd`` to already be in cbreak mode (see :func:`_menu_mode`) and reads
    the descriptor directly rather than through ``sys.stdin``, so a half-arrived
    escape sequence can be timed out instead of blocking.
    """
    if sys.platform == "win32":
        import msvcrt

        ch = msvcrt.getwch()
        if ch in ("\r", "\n"):
            return "enter"
        if ch == "\x03":
            return "ctrl_c"
        if ch == "\x1b":
            return "esc"
        if ch in ("\x00", "\xe0"):
            nxt = msvcrt.getwch()
            if nxt == "H":
                return "up"
            if nxt == "P":
                return "down"
            return ""
        return ch

    ch = os.read(fd, 1).decode("utf-8", "replace")
    if not ch:
        raise EOFError("terminal closed while waiting for a keystroke")
    if ch in ("\r", "\n"):
        return "enter"
    if ch == "\x03":
        return "ctrl_c"
    if ch == "\x1b":
        seq = _read_escape_tail(fd)
        if seq in ("[A", "OA"):
            return "up"
        if seq in ("[B", "OB"):
            return "down"
        return "esc"
    return ch


def _require_raw_mode(*, raw_ok: bool, required: bool) -> None:
    if required and not raw_ok:
        raise RuntimeError("Raw terminal mode is unavailable")


def _render_rows(options: list[SelectOption], active: int, width: int) -> list[str]:
    """Draw the options under their group headings, cut to *width* so no line wraps.

    The redraw moves the cursor up by the number of lines, so a wrapped line
    would leave part of the old menu behind.
    """
    label_width = min(max(8, width - 6), max(len(option.label) for option in options))
    rows: list[str] = []
    group = ""
    for i, option in enumerate(options):
        if option.group != group:
            group = option.group
            if rows:
                rows.append("")
            if group:
                rows.append(f"  \033[2m{_shorten(group, width - 4)}\033[0m")
        rows.append(_render_row(option, label_width, width, active=i == active))
    return rows


def _render_row(option: SelectOption, label_width: int, width: int, *, active: bool) -> str:
    label = _shorten(option.label, label_width).ljust(label_width)
    room = width - label_width - 7
    badge = _shorten(option.badge, room)
    description = _shorten(option.description, room - (len(badge) + 2 if badge else 0))
    row = f"  {_ACCENT_ON}❯ {label}\033[0m" if active else f"    {label}"
    if description:
        row += f"  \033[2m{description}\033[0m"
    if badge:
        row += f"  \033[32m{badge}\033[0m"
    return row


def _shorten(text: str, width: int) -> str:
    if len(text) <= width:
        return text
    return text[: width - 1] + "…" if width > 1 else ""


class _InlineMenu:
    """An arrow-key menu's rows and selection, redrawn in place on the terminal."""

    def __init__(self, options: list[SelectOption], default_index: int) -> None:
        self._options = options
        self._rows = options
        self._index = default_index
        self._drawn = 0
        common = [option for option in options if not option.less_common]
        if len(common) < len(options) and options[default_index] in common:
            self._rows = [*common, SelectOption(_MORE, "More…")]
            self._index = common.index(options[default_index])

    @property
    def selected(self) -> SelectOption:
        """The row the pointer is on."""
        return self._rows[self._index]

    def press(self, key: str) -> bool:
        """Apply a keypress, and return whether it chose the selected row."""
        if key in ("up", "k"):
            self._index = (self._index - 1) % len(self._rows)
        elif key in ("down", "j"):
            self._index = (self._index + 1) % len(self._rows)
        elif key.isdigit() and 1 <= int(key) <= len(self._rows):
            self._index = int(key) - 1
        elif key == "enter":
            if self.selected.value != _MORE:
                return True
            self._rows = self._options
            self._index = next(i for i, o in enumerate(self._rows) if o.less_common)
        return False

    def draw(self) -> None:
        """Draw the rows over the last ones, in one write so the menu never blinks."""
        lines = _render_rows(self._rows, self._index, shutil.get_terminal_size().columns)
        up = f"\033[{self._drawn}A" if self._drawn else ""
        body = "".join(f"\r{line}\033[K\n" for line in lines)
        # The key hint sits below the rows, and the cursor goes back up to where they end.
        sys.stdout.write(f"{up}{body}\033[K\n{_KEY_HINT}\033[K\r\033[1A")
        sys.stdout.flush()
        self._drawn = len(lines)

    def erase(self) -> None:
        """Remove the rows, leaving the cursor where they started."""
        sys.stdout.write(f"\033[{self._drawn}A\033[J")
        sys.stdout.flush()


def _arrow_select(
    console: Console,
    title: str,
    options: list[SelectOption],
    default_index: int = 0,
    *,
    require_raw: bool = False,
) -> str:
    """Inline arrow-key menu that redraws in place using ANSI cursor motion."""
    menu = _InlineMenu(options, max(0, min(default_index, len(options) - 1)))
    fd = _stdin_fd()
    with _menu_mode(fd) as raw_ok:
        _require_raw_mode(raw_ok=raw_ok, required=require_raw)
        # Group headings already say what the rows are for.
        if not any(option.group for option in options):
            console.print(f"  [dim]{title}[/dim]")
        sys.stdout.write(_HIDE_CURSOR)
        try:
            menu.draw()
            while True:
                key = _read_key(fd)
                if key == "ctrl_c":
                    raise KeyboardInterrupt
                if menu.press(key):
                    break
                menu.draw()
        except KeyboardInterrupt:
            # Erase the menu the way Enter does, so quitting doesn't leave a stale
            # option list above the shell prompt.
            menu.erase()
            console.print("  [yellow]✗[/yellow] [dim]Setup cancelled[/dim]")
            raise
        finally:
            sys.stdout.write(_SHOW_CURSOR)
            sys.stdout.flush()
        menu.erase()
        console.print(f"  [green]✓[/green] {menu.selected.label}", highlight=False)
        return menu.selected.value


def select_option(
    console: Console,
    title: str,
    options: list[SelectOption],
    *,
    default_index: int = 0,
    interactive_arrows: bool | None = None,
) -> str:
    """Prompt the user to pick one option (arrow keys on TTY, numbered fallback otherwise).

    Args:
        console: Where to print.
        title: The question above the options.
        options: The rows to choose from.
        default_index: The row that starts selected.
        interactive_arrows: Force arrow keys on or off, or None to detect them.

    Returns:
        The value of the chosen option.
    """
    if not options:
        raise ValueError("options must not be empty")
    default_idx = max(0, min(default_index, len(options) - 1))

    use_arrows = _supports_arrow_nav() if interactive_arrows is None else interactive_arrows
    if use_arrows:
        try:
            return _arrow_select(
                console,
                title,
                options,
                default_index=default_idx,
                require_raw=(interactive_arrows is None and sys.platform != "win32"),
            )
        except KeyboardInterrupt:
            raise
        except Exception:
            # Fall back cleanly to numbered Rich prompt if terminal ioctl fails.
            pass

    console.print(f"\n[bold]{title}[/bold]")
    for i, opt in enumerate(options, start=1):
        badge = f" [green]({opt.badge})[/green]" if opt.badge else ""
        desc = f"  [dim]{opt.description}[/dim]" if opt.description else ""
        console.print(f"  [cyan]{i}[/cyan] [bold]{opt.label}[/bold]{badge}{desc}")

    valid = [str(i) for i in range(1, len(options) + 1)]
    pick = Prompt.ask("Choose", choices=valid, default=str(default_idx + 1), console=console)
    return options[int(pick) - 1].value
