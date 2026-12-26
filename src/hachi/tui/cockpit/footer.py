"""CockpitFooter: bottom key-hints band for the Hachi Cockpit.

Shows the keys of the view, from nav.footer_keys(view_id), and then the ones that work in
every view, as ``key label`` pairs (key in BRAND, label in dim). They fit 80 columns.

Re-renders via ``set_view(view_id)``, which the screen calls on every view switch.
"""

from __future__ import annotations

from rich.text import Text
from textual.widgets import Static

from hachi.tui.cockpit.nav import common_keys, footer_keys
from hachi.tui.theme import BORDER_MUTED, BRAND, SURFACE

_DIM = "#6E6A74"


class CockpitFooter(Static):
    """Bottom one-line band showing contextual key hints.

    Usage::

        footer = CockpitFooter()
        footer.set_view("agents")

    The screen calls ``set_view`` after every ``go(view_id)`` call.
    """

    DEFAULT_CSS = f"""
    CockpitFooter {{
        height: 2;
        width: 1fr;
        background: {SURFACE};
        border-top: tall {BORDER_MUTED};
        padding: 0 1;
    }}
    """

    def __init__(
        self,
        *,
        name: str | None = None,
        id: str | None = None,
        classes: str | None = None,
    ) -> None:
        super().__init__(name=name, id=id, classes=classes)
        self._view_id: str = "dashboard"

    def on_mount(self) -> None:
        self._render_footer()

    def set_view(self, view_id: str) -> None:
        """Update the footer for *view_id* and re-render."""
        self._view_id = view_id
        self._render_footer()

    def _render_footer(self) -> None:
        """Build and apply the footer Rich Text renderable."""
        t = Text(no_wrap=True, overflow="ellipsis")
        for index, keys in enumerate((footer_keys(self._view_id), common_keys(self._view_id))):
            if index:
                t.append(" · ", style=_DIM)
            for position, hint in enumerate(keys):
                t.append("  " if position else "")
                t.append(hint.key, style=f"bold {BRAND}")
                t.append(f" {hint.label}", style=_DIM)
        self.update(t)
