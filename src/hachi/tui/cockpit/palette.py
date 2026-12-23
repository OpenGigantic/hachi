"""CommandPalette: command palette overlay for the Hachi Cockpit.

Centered modal (~60 wide) with a fuzzy-filtered list of all palette items
grouped by section (go to / do / open).  Up and down move the selection;
enter executes; escape closes.

Usage (from CockpitScreen)::

    self.app.push_screen(CommandPalette(self))
"""

from __future__ import annotations

from functools import partial
from typing import TYPE_CHECKING, ClassVar

from rich.text import Text
from textual import events, on
from textual.containers import Vertical, VerticalScroll
from textual.geometry import Region
from textual.screen import ModalScreen
from textual.widgets import Input, Static

from hachi.tui.cockpit.nav import PaletteItem, palette_items
from hachi.tui.cockpit.views.chat import ChatView
from hachi.tui.cockpit.views.memory import MemoryView
from hachi.tui.theme import BORDER_MUTED, BRAND, FOREGROUND, MUTED, NAVY, SURFACE

if TYPE_CHECKING:
    from collections.abc import Callable

    from textual.app import ComposeResult
    from textual.binding import BindingType

    from hachi.tui.cockpit.screen import CockpitScreen

_DIM = "#6E6A74"
_SELECTED_BG = "#2A2830"

# Section display order and labels
_SECTION_ORDER = ["go to", "do", "open"]

# Where the memory view shows the facts about the person, and the blocked writes.
_USER_LAYER = 3
_BLOCKED_LAYER = 5


def _fuzzy_match(query: str, text: str) -> bool:
    """Return True if every character of *query* appears in *text* in order.

    Case-insensitive subsequence match (fuzzy, not substring).

    Args:
        query: The user's search string.
        text: The item label to match against.

    Returns:
        True if *query* is a (case-insensitive) subsequence of *text*.
    """
    if not query:
        return True
    q = query.lower()
    t = text.lower()
    qi = 0
    for ch in t:
        if ch == q[qi]:
            qi += 1
            if qi == len(q):
                return True
    return False


def _filter_items(query: str, items: list[PaletteItem]) -> list[PaletteItem]:
    """Return items whose label (or section) matches *query*.

    Args:
        query: User search input (empty = all items).
        items: Full palette item list.

    Returns:
        Filtered list preserving original order.
    """
    if not query:
        return items
    return [i for i in items if _fuzzy_match(query, i.label) or _fuzzy_match(query, i.section)]


def _render_item(item: PaletteItem, *, selected: bool) -> Text:
    """Render a single palette item row as Rich Text.

    Args:
        item: The palette item to render.
        selected: Whether this item is currently highlighted.

    Returns:
        Rich Text with label on the left and key hint on the right.
    """
    bg = f"on {_SELECTED_BG}" if selected else ""
    t = Text(no_wrap=True)
    label_style = f"bold {FOREGROUND} {bg}" if selected else f"{FOREGROUND} {bg}"
    key_style = f"bold {NAVY} {bg}"
    # Left-pad label, right-align key hint
    t.append(f"  {item.label:<38}", style=label_style)
    t.append(f"{item.key:>8}  ", style=key_style)
    return t


def _render_section_header(section: str) -> Text:
    """Render a section divider row."""
    t = Text(no_wrap=True)
    t.append(f"  {section.upper()}\n", style=f"bold {_DIM}")
    return t


class CommandPalette(ModalScreen[None]):
    """Fuzzy-filtered command palette overlay.

    Args:
        cockpit_screen: Reference to the CockpitScreen for dispatching actions.
    """

    DEFAULT_CSS = f"""
    CommandPalette {{
        align: center top;
    }}

    CommandPalette > Vertical#palette-box {{
        width: 62;
        height: auto;
        max-height: 80vh;
        background: {SURFACE};
        border: tall {BORDER_MUTED};
        margin-top: 4;
    }}

    CommandPalette Input#palette-input {{
        background: {SURFACE};
        border: tall {BORDER_MUTED};
        color: {FOREGROUND};
        height: 3;
        padding: 0 2;
    }}

    CommandPalette VerticalScroll#palette-list {{
        height: auto;
        max-height: 50vh;
        padding: 0;
    }}

    CommandPalette Static.palette-item {{
        height: 1;
        width: 1fr;
    }}

    CommandPalette Static.palette-hint {{
        color: {MUTED};
        padding: 0 2;
        height: 1;
    }}
    """

    BINDINGS: ClassVar[list[BindingType]] = [
        ("escape", "dismiss", "Close"),
    ]

    def __init__(
        self,
        cockpit_screen: CockpitScreen,
        name: str | None = None,
        id: str | None = None,
        classes: str | None = None,
    ) -> None:
        super().__init__(name=name, id=id, classes=classes)
        self._cockpit_screen = cockpit_screen
        self._all_items: list[PaletteItem] = palette_items()
        self._filtered: list[PaletteItem] = list(self._all_items)
        self._selected: int = 0

    # ------------------------------------------------------------------
    # Composition
    # ------------------------------------------------------------------

    def compose(self) -> ComposeResult:
        """Yield the palette box with input, list, and footer hint."""
        with Vertical(id="palette-box"):
            yield Input(
                placeholder="go to  do  open...",
                id="palette-input",
            )
            with VerticalScroll(id="palette-list"):
                yield Static("", id="palette-content")
            yield Static(
                "↵ run   ↑↓ move   esc close",
                classes="palette-hint",
            )

    def on_mount(self) -> None:
        """Focus the input and render the initial list."""
        self.query_one("#palette-input", Input).focus()
        self._rebuild_list()

    # ------------------------------------------------------------------
    # Input handler
    # ------------------------------------------------------------------

    @on(Input.Changed, "#palette-input")
    def _on_input_changed(self, event: Input.Changed) -> None:
        """Filter the list when the query changes."""
        query = event.value.strip()
        self._filtered = _filter_items(query, self._all_items)
        self._selected = 0
        self._rebuild_list()

    # ------------------------------------------------------------------
    # Key handling (up/down/enter; the input takes the other keys)
    # ------------------------------------------------------------------

    def on_key(self, event: events.Key) -> None:
        """Handle navigation and selection keys inside the palette."""
        if event.key == "down":
            self._selected = min(self._selected + 1, len(self._filtered) - 1)
            self._rebuild_list()
        elif event.key == "up":
            self._selected = max(self._selected - 1, 0)
            self._rebuild_list()
        elif event.key == "enter":
            self._execute_selected()
        else:
            return
        event.prevent_default()
        event.stop()  # The app would try the key on a window that the command has opened.

    # ------------------------------------------------------------------
    # Rendering
    # ------------------------------------------------------------------

    def _rebuild_list(self) -> None:
        """Re-render the palette item list with current filter + selection."""
        content = self.query_one("#palette-content", Static)

        if not self._filtered:
            content.update(Text("  no matches", style=MUTED))
            return

        # Group by section while preserving order
        sections: dict[str, list[tuple[int, PaletteItem]]] = {s: [] for s in _SECTION_ORDER}
        for global_idx, item in enumerate(self._filtered):
            sec = item.section if item.section in sections else "do"
            sections[sec].append((global_idx, item))

        t = Text(no_wrap=False)
        line = selected_line = 0
        for section in _SECTION_ORDER:
            group = sections[section]
            if not group:
                continue
            t.append_text(_render_section_header(section))
            line += 1
            for idx, item in group:
                selected = idx == self._selected
                if selected:
                    selected_line = line
                t.append_text(_render_item(item, selected=selected))
                t.append("\n")
                line += 1

        content.update(t)
        pane = self.query_one("#palette-list", VerticalScroll)
        # The section's title comes into view with its first item.
        pane.scroll_to_region(Region(0, max(selected_line - 1, 0), 1, 2), animate=False)

    # ------------------------------------------------------------------
    # Execution
    # ------------------------------------------------------------------

    def _execute_selected(self) -> None:
        """Execute the currently selected palette item and dismiss."""
        if not self._filtered:
            return
        self._selected = max(0, min(self._selected, len(self._filtered) - 1))
        item = self._filtered[self._selected]
        self.dismiss()
        self._dispatch_action(item)

    def _dispatch_action(self, item: PaletteItem) -> None:
        """Dispatch *item*'s action to the cockpit screen.

        Args:
            item: The selected PaletteItem whose ``action`` token to dispatch.
        """
        screen = self._cockpit_screen
        action = item.action

        if action.startswith("go:"):
            view_id = action[3:]
            screen.go(view_id)

        elif action == "do:approve_all":
            self._approve_all()

        else:
            commands: dict[str, Callable[[], object]] = {
                "do:stop_task": self._stop_task,
                "do:switch_model": partial(screen.go, "settings"),
                "do:change_tier": partial(screen.go, "governance"),
                "do:add_fact": self._add_fact,
                "do:quit": partial(screen.app.call_later, screen.app.action_quit),
                "open:approval": screen.open_approval_modal,
                "open:memory_user": partial(self._open_memory, _USER_LAYER),
                "open:memory_blocked": partial(self._open_memory, _BLOCKED_LAYER),
                "open:help": screen.open_help,
            }
            commands[action]()

    def _stop_task(self) -> None:
        """Stop the running turn of the chat, or say that there is none."""
        chat = self._cockpit_screen.query_one(ChatView)
        if chat.is_working:
            chat.handle_escape()
        else:
            self._cockpit_screen.notify_toast("no task is running", color=NAVY)

    def _open_memory(self, layer: int) -> MemoryView:
        """Show one layer of the memory."""
        self._cockpit_screen.go("memory")
        memory = self._cockpit_screen.query_one(MemoryView)
        memory.select_layer(layer)
        return memory

    def _add_fact(self) -> None:
        """Ask for a fact about the person."""
        self._open_memory(_USER_LAYER).add_fact()

    def _approve_all(self) -> None:
        """Approve all pending approvals and say how many."""
        screen = self._cockpit_screen
        data = screen.cockpit_data
        answers = [data.decide_approval(approval.id, "allow") for approval in data.approvals()]
        approved = sum(1 for answer in answers if answer)
        screen.notify_toast(
            f"approved {approved} of {len(answers)} pending" if answers else "no pending approvals",
            color=BRAND,
        )
