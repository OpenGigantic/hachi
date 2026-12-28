"""The message input of the chat."""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING

from textual.message import Message
from textual.widgets import TextArea

from hachi.tui.theme import FOREGROUND

if TYPE_CHECKING:
    from textual import events

# The keys that add a line. Many terminals send Shift+Enter and Alt+Enter as a plain Enter,
# so Ctrl+J, which arrives as itself everywhere, is the one to promise. Textual names Enter
# with a modifier "\r" when it comes in xterm's format instead of kitty's.
_NEW_LINE_KEYS = frozenset({"ctrl+j", "shift+enter", "alt+enter", "shift+\r", "alt+\r"})

_WRITE_HINT = "ask hachi…  (↵ send · ⌃J new line)"
_SHORTCUTS_HINT = "shortcuts are on · type to write, or press ↵"


class Composer(TextArea):
    """A text input that sends on Enter and grows with its text.

    Pasted text keeps its lines. The keys that scroll go to the transcript: Page Up and
    Page Down always, Home and End while there is no text to move through.
    """

    DEFAULT_CSS = f"""
    Composer {{
        width: 1fr;
        height: auto;
        max-height: 8;
        padding: 0 1;
        border: none;
        background: transparent;
        color: {FOREGROUND};
    }}
    Composer:focus {{
        border: none;
    }}
    """

    @dataclass
    class Submitted(Message):
        """The person pressed Enter.

        Attributes:
            text: What they wrote. The input is empty again.
        """

        text: str

    @dataclass
    class Scrolled(Message):
        """The person pressed a key that scrolls the transcript.

        Attributes:
            key: ``pageup``, ``pagedown``, ``home``, or ``end``.
        """

        key: str

    def __init__(self, *, id: str) -> None:
        super().__init__(
            id=id,
            compact=True,
            highlight_cursor_line=False,
            show_line_numbers=False,
            placeholder=_WRITE_HINT,
        )

    @property
    def value(self) -> str:
        """What is written so far. Setting it puts the cursor at the end."""
        return self.text

    @value.setter
    def value(self, text: str) -> None:
        self.text = text
        self.move_cursor(self.document.end)

    def write(self, text: str) -> None:
        """Take the focus and add *text* at the cursor."""
        self.focus()
        self.insert(text)

    async def _on_key(self, event: events.Key) -> None:
        """Send on Enter, and pass the scrolling keys on. The rest is ordinary typing."""
        scrolls = event.key in ("pageup", "pagedown") or (
            event.key in ("home", "end") and not self.text
        )
        if event.key == "enter":
            text, self.value = self.text, ""
            self.post_message(self.Submitted(text))
        elif event.key in _NEW_LINE_KEYS:
            self.insert("\n")
        elif scrolls:
            self.post_message(self.Scrolled(event.key))
        else:
            return
        event.stop()
        event.prevent_default()

    def on_focus(self) -> None:
        """Say how to send."""
        self.placeholder = _WRITE_HINT

    def on_blur(self) -> None:
        """Say that keys are shortcuts now."""
        self.placeholder = _SHORTCUTS_HINT
