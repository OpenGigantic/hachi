"""Show only the rows of a view that contain a text."""

from __future__ import annotations

from dataclasses import fields
from typing import TYPE_CHECKING, ClassVar, TypeVar

from textual.containers import Vertical
from textual.screen import ModalScreen
from textual.widgets import Input, Static

from hachi.tui.cockpit.base import CockpitView
from hachi.tui.theme import BORDER_MUTED, FOREGROUND, MUTED, SURFACE

if TYPE_CHECKING:
    from _typeshed import DataclassInstance
    from textual.app import ComposeResult
    from textual.binding import BindingType

    from hachi.tui.cockpit.data import CockpitData

_Row = TypeVar("_Row", bound="DataclassInstance")


class SearchWindow(ModalScreen[str | None]):
    """Asks for a text. It returns None when the person cancels."""

    DEFAULT_CSS = f"""
    SearchWindow {{
        align: center middle;
    }}
    SearchWindow > Vertical {{
        width: 60;
        height: auto;
        background: {SURFACE};
        border: tall {BORDER_MUTED};
        padding: 1 2;
    }}
    SearchWindow #search-title {{
        color: {FOREGROUND};
    }}
    SearchWindow #search-keys {{
        color: {MUTED};
    }}
    """

    BINDINGS: ClassVar[list[BindingType]] = [("escape", "dismiss", "Cancel")]

    def __init__(self, title: str, text: str, keys: str) -> None:
        """Create the window.

        Args:
            title: What the text is for.
            text: The text in use now.
            keys: What the keys do.
        """
        super().__init__()
        self._title = title
        self._text = text
        self._keys = keys

    def compose(self) -> ComposeResult:
        """Yield the title, the input, and the keys."""
        with Vertical():
            yield Static(self._title, id="search-title", markup=False)
            yield Input(self._text, id="search-text")
            yield Static(self._keys, id="search-keys", markup=False)

    def on_input_submitted(self, event: Input.Submitted) -> None:
        """Return what was typed."""
        self.dismiss(event.value.strip())


class FilterableView(CockpitView):
    """A view with rows, of which ``/`` shows the ones that contain a text."""

    _data: CockpitData | None = None
    _filter: str = ""
    _filter_note: str = ""

    def on_filter(self) -> None:
        """Ask which rows to show (key: /)."""
        window = SearchWindow(
            f"Show only the {self.view_id} that contain",
            self._filter,
            "↵ apply, or show all when empty   esc cancel",
        )
        self.app.push_screen(window, self._apply_filter)

    def _apply_filter(self, text: str | None) -> None:
        if text is None or self._data is None:
            return
        self._filter = text
        self.populate(self._data)

    def _filtered(self, rows: list[_Row]) -> list[_Row]:
        """Return the rows to show, and note how many there are of how many."""
        if not self._filter:
            self._filter_note = ""
            return rows
        shown = [row for row in rows if self._filter.lower() in _text_of(row)]
        self._filter_note = f'"{self._filter}": {len(shown)} of {len(rows)} shown, / changes that'
        return shown


def _text_of(row: DataclassInstance) -> str:
    return " ".join(str(getattr(row, field.name)) for field in fields(row)).lower()
