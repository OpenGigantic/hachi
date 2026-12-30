"""HelpModal: the keys of the Hachi Cockpit.

Two columns that fit a terminal of 80 by 24. Press ``?`` or ``escape`` to close.

Usage (from CockpitScreen)::

    self.app.push_screen(HelpModal())
"""

from __future__ import annotations

from typing import TYPE_CHECKING, ClassVar

from rich.text import Text
from textual.containers import Horizontal, Vertical
from textual.screen import ModalScreen
from textual.widgets import Static

from hachi.tui.cockpit.nav import VIEWS
from hachi.tui.theme import BORDER_MUTED, FOREGROUND, MUTED, NAVY, SURFACE

if TYPE_CHECKING:
    from collections.abc import Sequence

    from textual.app import ComposeResult
    from textual.binding import BindingType

_DIM = "#6E6A74"

# Every key here has a handler. Keep it that way when a key goes.
_EVERYWHERE: Sequence[tuple[str, str]] = (
    ("⌃K", "commands"),
    ("⌃O", "chat or cockpit"),
    ("⌃R", "refresh"),
    ("⌃C", "stop, or clear the text"),
    ("⌃C ⌃C", "quit"),
    ("⌃Q", "quit"),
)
_CHAT: Sequence[tuple[str, str]] = (
    ("↵", "send"),
    ("⌃J", "new line"),
    ("PgUp PgDn", "scroll"),
    ("Home End", "first or last message"),
    ("esc", "stop the task"),
    ("esc", "shortcuts on, when idle"),
    ("a", "open a waiting approval"),
)
_COCKPIT: Sequence[tuple[str, str]] = (
    ("↑↓  j k", "move"),
    ("↵  i", "details on or off"),
    ("/", "filter or search"),
    ("y n A", "allow, deny, always allow"),
)


def _group(title: str, keys: Sequence[tuple[str, str]]) -> Text:
    """Return one group of keys under its title."""
    text = Text()
    text.append(f"{title}\n", style=f"bold {_DIM}")
    for key, what in keys:
        text.append(f"{key:<10}", style=f"bold {NAVY}")
        text.append(f"{what}\n", style=FOREGROUND)
    return text


def _go_to() -> Text:
    """Return the keys that open a view, two on a row."""
    text = Text()
    text.append("go to, with the shortcuts on\n", style=f"bold {_DIM}")
    half = (len(VIEWS) + 1) // 2
    for left, right in zip(VIEWS[:half], VIEWS[half:], strict=True):
        for view, end in ((left, ""), (right, "\n")):
            text.append(f"g {view.mnemonic}  ", style=f"bold {NAVY}")
            text.append(f"{view.label:<12}{end}", style=FOREGROUND)
    return text


class HelpModal(ModalScreen[None]):
    """The keys, in two columns. Press ``?`` or ``escape`` to dismiss."""

    DEFAULT_CSS = f"""
    HelpModal {{
        align: center middle;
    }}

    HelpModal > Vertical {{
        width: 78;
        height: auto;
        max-height: 100%;
        overflow-y: auto;
        background: {SURFACE};
        border: tall {BORDER_MUTED};
        padding: 1 2;
    }}

    HelpModal Horizontal {{
        height: auto;
    }}

    HelpModal Static.help-col {{
        width: 1fr;
        height: auto;
        padding-right: 1;
        color: {FOREGROUND};
    }}

    HelpModal Static.help-footer {{
        color: {MUTED};
        margin-top: 1;
        text-align: center;
    }}
    """

    BINDINGS: ClassVar[list[BindingType]] = [
        ("escape", "dismiss", "Close"),
        ("question_mark", "dismiss", "Close"),
    ]

    def compose(self) -> ComposeResult:
        """Yield the two columns and how to close the window."""
        gap = Text("\n")
        with Vertical():
            with Horizontal():
                left = Text.assemble(_group("everywhere", _EVERYWHERE), gap, _group("chat", _CHAT))
                yield Static(left, classes="help-col")
                right = Text.assemble(_go_to(), gap, _group("cockpit views", _COCKPIT))
                yield Static(right, classes="help-col")
            yield Static(
                "more keys are at the bottom of each view   esc · close", classes="help-footer"
            )
