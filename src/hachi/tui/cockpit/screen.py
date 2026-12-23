"""CockpitScreen: the single Textual Screen for the Hachi Cockpit.

Implements the full keyboard model from the design's ``onKey`` handler:
- g-prefix navigation (0.9 s window)
- ctrl+k / : → command palette
- ctrl+o → altitude toggle (chat ↔ last cockpit view)
- ctrl+r → snapshot refresh
- ? → help modal
- j/k / arrows → move_selection on active view
- enter/i → toggle_inspector
- escape → close inspector
- / → on_filter on the active view
- y/n/A → decide_top on approvals / dashboard views
- dashboard drill-down shortcuts a/p/t/r/l
- 1-6 → memory rail layers

Public methods (stable; do NOT rename these)
----------------------------------------------
``go(view_id)``           Switch to a view by id.
``toggle_altitude()``     Toggle between chat and the last cockpit view.
``open_palette()``        Open the command palette overlay.
``open_help()``           Open the help keymap overlay.
``notify_toast(text, glyph, color)``  Show a Textual notify toast.

The screen reads ``self.app.cockpit_data`` if present; otherwise it constructs
``CockpitData(None)`` (offline mode).
"""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING, ClassVar, cast

from textual.binding import Binding
from textual.css.query import NoMatches
from textual.screen import Screen
from textual.widgets import ContentSwitcher

from hachi.tui.cockpit.approval import ApprovalModal
from hachi.tui.cockpit.footer import CockpitFooter
from hachi.tui.cockpit.help import HelpModal
from hachi.tui.cockpit.nav import VIEWS, view_by_mnemonic
from hachi.tui.cockpit.palette import CommandPalette
from hachi.tui.cockpit.trust_bar import TrustBar
from hachi.tui.cockpit.views import VIEW_REGISTRY
from hachi.tui.cockpit.views.chat import ChatView
from hachi.tui.theme import BRAND, NAVY

if TYPE_CHECKING:
    from textual import events
    from textual.app import ComposeResult
    from textual.binding import BindingType
    from textual.timer import Timer
    from textual.widget import Widget

    from hachi.tui.cockpit.data import CockpitData

log = logging.getLogger(__name__)

# Chat is the default Focus altitude of the design spec, so a fresh launch
# lands on a composer instead of a read-only dashboard.
_DEFAULT_VIEW = "chat"
# The cockpit home that ⌃O returns to from chat.
_COCKPIT_HOME = "dashboard"
# How long the g-prefix window stays open (seconds)
_G_PREFIX_TIMEOUT = 0.9

# Chat keys that scroll the transcript.
_SCROLL_KEYS = frozenset({"pageup", "pagedown", "home", "end"})

# Data-view keys that move the selection, and by how many rows.
_SELECTION_STEPS = {"j": 1, "down": 1, "k": -1, "up": -1}

# Keys that decide the top pending approval, by (view, key).
_DECISION_KEYS = {
    ("approvals", "y"): "allow",
    ("approvals", "n"): "deny",
    ("approvals", "A"): "always",
    ("dashboard", "y"): "allow",
    ("dashboard", "n"): "deny",
}

# View-specific keys that call a method on the active view, by (view, key).
_VIEW_COMMANDS = {
    # Connections, e: turn the selected capability on or off.
    ("connections", "e"): "toggle_capability",
    # Governance:
    # a: apply the selected authoring target's pending patch
    # v: revert the selected authoring target to disk
    # T: cycle permission tier (sandbox → guided → unrestricted)
    ("governance", "a"): "authoring_apply",
    ("governance", "v"): "authoring_revert",
    ("governance", "T"): "change_tier",
    # Memory, x: delete the selected vault fact; a: open the add-fact modal.
    ("memory", "x"): "delete_selected",
    ("memory", "a"): "add_fact",
    # Settings, m: cycle to the next available model.
    ("settings", "m"): "switch_model",
    # Tasks, left and right: show another tab.
    ("tasks", "left"): "previous_tab",
    ("tasks", "right"): "next_tab",
}

# Memory, 1 to 6: show the rail layer with that number (the rail has six layers).
_MEMORY_LAYER_KEYS = {str(number): number - 1 for number in range(1, 7)}

# Dashboard drill-down keys and the view each one opens.
_DASHBOARD_JUMPS = {
    "a": "approvals",
    "p": "approvals",
    "t": "tasks",
    "r": "resources",
    "l": "audit",
}


class CockpitScreen(Screen[None]):
    """The single cockpit surface.

    Layout
    ------
    TrustBar (top, height 4)
    ContentSwitcher (middle, 1fr; holds all 12 view widgets)
    CockpitFooter (bottom, height 2)
    """

    # Focus is set per view by _focus_current_view(): the chat composer takes it,
    # data views release it. Turning auto-focus off keeps Textual from grabbing
    # whatever focusable widget a data view happens to compose first.
    AUTO_FOCUS = ""

    # ⌃K is bound by Input (delete to end of line), so the cockpit chord needs
    # priority to reach the screen while the composer holds focus.
    BINDINGS: ClassVar[list[BindingType]] = [
        Binding("ctrl+k", "palette", "palette", show=False, priority=True),
    ]

    DEFAULT_CSS = """
    CockpitScreen {
        layout: vertical;
        background: #16151A;
    }

    CockpitScreen > ContentSwitcher {
        height: 1fr;
        width: 1fr;
        border: none;
    }
    """

    def __init__(
        self, name: str | None = None, id: str | None = None, classes: str | None = None
    ) -> None:
        super().__init__(name=name, id=id, classes=classes)
        self._current_view: str = _DEFAULT_VIEW
        self._last_cockpit: str = _COCKPIT_HOME
        self._g_prefix: bool = False
        self._g_timer: Timer | None = None
        self._inspector_open: bool = True

    # ------------------------------------------------------------------
    # Composition
    # ------------------------------------------------------------------

    def compose(self) -> ComposeResult:
        """Yield TrustBar → ContentSwitcher (all 12 views) → CockpitFooter."""
        yield TrustBar(id="cockpit-trust-bar")
        # The switcher matches children by widget id (view-<view_id>), so the
        # initial value needs the view- prefix too; without it no pane is active.
        with ContentSwitcher(initial=f"view-{_DEFAULT_VIEW}", id="cockpit-switcher"):
            for meta in VIEWS:
                view_cls = VIEW_REGISTRY[meta.view_id]
                yield view_cls(id=f"view-{meta.view_id}")
        yield CockpitFooter(id="cockpit-footer")

    # ------------------------------------------------------------------
    # Mount: populate initial view
    # ------------------------------------------------------------------

    def on_mount(self) -> None:
        """Populate the initial view, seed the trust bar, and start auto-refresh."""
        self._refresh_trust_bar()
        self._populate_current_view()
        self._update_footer()
        self._focus_current_view()
        self.set_interval(3.0, self._cockpit_auto_refresh)

    def _cockpit_auto_refresh(self) -> None:
        """Periodic background refresh (every 3 s).

        Always refreshes the trust bar.  Re-populates the active view only when:
        - This screen is on top of the app screen stack (no modal/overlay open).
        - The active view is NOT the chat view (chat owns its own SSE stream).
        """
        # Guard: skip if another screen (modal/overlay) is on top.
        if self.app.screen is not self:
            return

        self._refresh_trust_bar()

        if self._current_view != "chat":
            self._populate_current_view()

    # ------------------------------------------------------------------
    # Data access
    # ------------------------------------------------------------------

    @property
    def cockpit_data(self) -> CockpitData:
        """Return CockpitData from the app, or construct an offline instance."""
        if hasattr(self.app, "cockpit_data"):
            # self.app is typed as App; cockpit_data is a custom attr we add in CockpitApp.
            return cast("CockpitData", self.app.cockpit_data)
        # Lazy offline fallback
        from hachi.tui.cockpit.data import CockpitData

        return CockpitData(None)

    # ------------------------------------------------------------------
    # Public navigation API
    # ------------------------------------------------------------------

    def go(self, view_id: str) -> None:
        """Switch to *view_id*.

        Updates the ContentSwitcher, TrustBar label, footer, and calls populate().
        """
        if view_id not in VIEW_REGISTRY:
            self.notify_toast(f"unknown view: {view_id}", glyph="✗", color=BRAND)
            return

        if view_id != "chat":
            self._last_cockpit = view_id
        self._current_view = view_id

        # Switch the content pane
        switcher = self.query_one("#cockpit-switcher", ContentSwitcher)
        switcher.current = f"view-{view_id}"

        # Update chrome
        self._refresh_trust_bar()
        self._update_footer()
        self._populate_current_view()
        self._focus_current_view()

    def toggle_altitude(self) -> None:
        """Toggle between chat (focus) and the last cockpit view."""
        if self._current_view == "chat":
            self.go(self._last_cockpit)
        else:
            self.go("chat")

    def action_palette(self) -> None:
        """Open the command palette from the ⌃K binding."""
        self.open_palette()

    def open_palette(self) -> None:
        """Open the command palette overlay.

        Signature is stable; do not change it.
        """
        self.app.push_screen(CommandPalette(self))

    def open_help(self) -> None:
        """Open the help keymap overlay.

        Signature is stable; do not change it.
        """
        self.app.push_screen(HelpModal())

    def open_approval_modal(self) -> None:
        """Open the approval detail modal for the top pending approval.

        Signature is stable; do not change it.
        """
        approvals = self.cockpit_data.approvals()
        if approvals:
            self.app.push_screen(ApprovalModal(approvals[0], self))
        else:
            self.notify_toast("no approvals waiting. Hachi is resting", color=NAVY)

    def notify_toast(self, text: str, glyph: str = "", color: str = NAVY) -> None:  # noqa: ARG002 (a stable signature, see the module docstring)
        """Show a Textual notify toast.

        Args:
            text: Toast message text.
            glyph: Optional leading icon (ignored in Textual notify but kept for
                   API parity with the design model).
            color: Not used by Textual's notify; reserved for future overlay toasts.
        """
        prefix = f"{glyph} " if glyph else ""
        self.app.notify(f"{prefix}{text}")

    # ------------------------------------------------------------------
    # Keyboard model (mirrors design's onKey exactly)
    # ------------------------------------------------------------------

    def on_key(self, event: events.Key) -> None:
        """Handle the full keyboard model from the design prototype."""
        if self._handle_key(event):
            event.prevent_default()
            event.stop()  # The app would try the key on a window that this one has opened.

    def _handle_key(self, event: events.Key) -> bool:
        """Run the action for *event*'s key and return whether it consumed the key."""
        key = event.key

        # g-prefix armed: next letter routes to a view
        if self._g_prefix:
            self._end_g_prefix(event)
            return True

        # ctrl chords (⌃K is a priority binding, so it never reaches here)
        if (event.is_printable is False or key.startswith("ctrl+")) and self._handle_ctrl_key(
            key.replace("ctrl+", "")
        ):
            return True

        if key == "g":
            # g-prefix arm
            self._g_prefix = True
            self._g_timer = self.set_timer(_G_PREFIX_TIMEOUT, self._clear_g_prefix)
        elif key == "colon":
            # Command palette via colon
            self.open_palette()
        elif key == "question_mark":
            self.open_help()
        elif self._current_view == "chat":
            return self._handle_chat_key(event)
        else:
            return self._handle_data_view_key(key)
        return True

    def _end_g_prefix(self, event: events.Key) -> None:
        """Close the g-prefix window and go to the view whose mnemonic was pressed.

        In chat, any other key means that the person writes a word with a g.
        """
        if self._g_timer is not None:
            self._g_timer.stop()
            self._g_timer = None
        self._g_prefix = False
        meta = view_by_mnemonic(event.key)
        if meta is not None:
            self.go(meta.view_id)
        elif event.key != "escape":
            self._write_in_chat("g" + (event.character or "" if event.is_printable else ""))

    def _write_in_chat(self, text: str) -> None:
        """Continue in the composer with *text*, when the chat is in front."""
        if self._current_view == "chat":
            self.query_one(ChatView).write(text)

    def on_paste(self, event: events.Paste) -> None:
        """Put pasted text into the composer when nothing has the focus."""
        if self.focused is None:
            self._write_in_chat(event.text)

    def _handle_ctrl_key(self, ctrl_char: str) -> bool:
        """Run the ⌃O or ⌃R action and return whether *ctrl_char* was one of them."""
        if ctrl_char == "o":
            self.toggle_altitude()
        elif ctrl_char == "r":
            self.notify_toast("snapshot refreshed", glyph="⟳", color=NAVY)
            self._populate_current_view()
        else:
            return False
        return True

    def _handle_chat_key(self, event: events.Key) -> bool:
        """Handle a key in the chat and return whether it consumed the key.

        A focused composer takes every key that types, so what arrives here then is only
        what it leaves. Without the focus, a key that is no shortcut starts a message.
        """
        chat, key = self.query_one(ChatView), event.key
        if key == "enter":
            chat.activate_selected()
        elif key == "escape":
            # Blurring the composer hands the keyboard back to the operator
            # keymap, where the g prefix and the hotkeys are live.
            if not chat.handle_escape():
                self.set_focus(None)
        elif key in _SCROLL_KEYS:
            chat.scroll_transcript(key)
        elif key == "a" and self.cockpit_data.approvals():
            self.open_approval_modal()
        elif event.is_printable and event.character:
            chat.write(event.character)
        else:
            return False
        return True

    def _handle_data_view_key(self, key: str) -> bool:
        """Handle a key on a cockpit data view and return whether it consumed the key."""
        view = self._current_view
        active = self._active_view()
        if key in _SELECTION_STEPS:
            self._dispatch_optional(active, "move_selection", _SELECTION_STEPS[key])
        elif key in ("enter", "i"):
            self._dispatch_optional(active, "toggle_inspector")
            self._inspector_open = not self._inspector_open
        elif key == "escape":
            # Close inspector
            self._inspector_open = False
            self._dispatch_optional(active, "toggle_inspector")
        elif key == "slash":
            self._dispatch_optional(active, "on_filter")
        elif (view, key) in _DECISION_KEYS:
            self._handle_decide_top(active, _DECISION_KEYS[view, key])
        elif view == "memory" and key in _MEMORY_LAYER_KEYS:
            self._dispatch_optional(active, "select_layer", _MEMORY_LAYER_KEYS[key])
        elif (view, key) in _VIEW_COMMANDS:
            self._dispatch_optional(active, _VIEW_COMMANDS[view, key])
        elif view == "dashboard" and key in _DASHBOARD_JUMPS:
            self.go(_DASHBOARD_JUMPS[key])
        else:
            return False
        return True

    def _clear_g_prefix(self) -> None:
        """Clear the g-prefix window after the timer fires."""
        self._g_prefix = False
        self._g_timer = None
        self._write_in_chat("g")

    # ------------------------------------------------------------------
    # Internal helpers
    # ------------------------------------------------------------------

    def _active_view(self) -> Widget | None:
        """Return the currently active CockpitView widget, or None."""
        try:
            return self.query_one(f"#view-{self._current_view}")
        except NoMatches:
            return None

    def _focus_current_view(self) -> None:
        """Focus the chat composer, or release focus on a cockpit data view.

        The keymap follows focus (design spec, "Navigation & focus"): a focused
        text input types printable keys, so the g prefix and the single-key
        hotkeys are live only once no input holds focus.
        """
        if self._current_view == "chat":
            self._dispatch_optional(self._active_view(), "activate_selected")
            return
        self.set_focus(None)

    def _dispatch_optional(self, widget: Widget | None, method: str, *args: object) -> None:
        """Call *method* on *widget* if it exists, silently skipping if absent."""
        if widget is None:
            return
        fn = getattr(widget, method, None)
        if callable(fn):
            fn(*args)

    def _populate_current_view(self) -> None:
        """Call populate() on the currently active view."""
        active = self._active_view()
        if active is not None and hasattr(active, "populate"):
            try:
                active.populate(self.cockpit_data)
            except Exception as exc:
                # Boundary: one view failing to render must not take down the cockpit.
                log.exception("populating the %s view failed", self._current_view)
                self.notify_toast(f"populate error: {exc}", glyph="✗", color=BRAND)

    def _refresh_trust_bar(self) -> None:
        """Fetch trust_bar data and update the TrustBar widget."""
        try:
            data = self.cockpit_data
            label = self._current_view if data.is_live else f"{self._current_view} · sample data"
            tb = self.query_one("#cockpit-trust-bar", TrustBar)
            is_working = self.query_one(ChatView).is_working
            tb.set_snapshot(data.trust_bar(), view_label=label, is_working=is_working)
        except Exception as exc:
            # Boundary: a trust bar that fails to render must not take down the cockpit.
            log.exception("refreshing the trust bar failed")
            self.notify_toast(f"trust bar error: {exc}", glyph="✗", color=BRAND)

    def _update_footer(self) -> None:
        """Update the footer for the current view."""
        try:
            footer = self.query_one("#cockpit-footer", CockpitFooter)
        except NoMatches:
            return
        footer.set_view(self._current_view)

    def _handle_decide_top(self, active: Widget | None, action: str) -> None:
        """Dispatch *decide_top(action)* then refresh the trust bar + show a toast.

        Keeps the post-action cycle (decide → re-fetch → toast) in one place so
        both the approvals view and the dashboard view share identical behavior.

        Args:
            active: The currently active CockpitView widget (may be None).
            action: One of 'allow', 'deny', 'always'.
        """
        if not self.cockpit_data.approvals():
            self.notify_toast("no approvals waiting", color=NAVY)
            return
        self._dispatch_optional(active, "decide_top", action)
        self._refresh_trust_bar()
        _labels = {"allow": "allowed", "deny": "denied", "always": "always allowed"}
        label = _labels.get(action, action)
        self.notify_toast(f"{label} · Hachi resumed", color=NAVY)
