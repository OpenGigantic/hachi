"""CockpitApp: self-contained Textual host for the Hachi Cockpit.

Can be run independently (for development / testing) or imported by the main
HachiTextualApp.

Usage::

    # Offline / placeholder data
    app = CockpitApp()
    app.run()

    # Online mode (gateway at given URL)
    app = CockpitApp(base_url="http://127.0.0.1:8787", token="my-token")
    app.run()

    # Programmatic test
    async with CockpitApp().run_test() as pilot:
        await pilot.press("g", "d")  # navigate to dashboard
"""

from __future__ import annotations

import asyncio
import logging
import math
import signal
import sys
import threading
import time
from typing import TYPE_CHECKING

from textual.app import App

from hachi.tui.cockpit.data import CockpitData
from hachi.tui.cockpit.screen import CockpitScreen
from hachi.tui.cockpit.views.chat import ChatView
from hachi.tui.theme import HACHI_THEME

if TYPE_CHECKING:
    from collections.abc import Callable

# A second Ctrl+C within this time closes the app.
_CTRL_C_SECONDS = 3.0
_OPENING_NOTICE_SECONDS = 30.0

# ---------------------------------------------------------------------------
# Shared CSS for the cockpit chrome.
# View agents can reference these class names in their own DEFAULT_CSS.
#
# Stable classes / IDs (do NOT rename; the view widgets use these):
#   #cockpit-trust-bar: the TrustBar band
#   #cockpit-switcher: the ContentSwitcher holding all 12 view widgets
#   #cockpit-footer: the CockpitFooter band
#   #view-<view_id>: individual view widgets (e.g. #view-agents)
#   .ct-row: a row in CockpitTable
#   .ct-row.selected: selected row in CockpitTable
#   #ct-main: table main pane
#   #ct-inspector: table inspector panel
#   #ct-inspector.visible: inspector when shown
#   #ct-tabs: table tabs row
#   #ct-header: table column header row
#   #ct-rows: scrollable rows container
#   #ct-footer: table status/countdown footer
# ---------------------------------------------------------------------------

_COCKPIT_CSS = """
/* ── Canvas ─────────────────────────────────────────────────────── */
Screen {
    background: #16151A;
    color: #FBF7EF;
}

/* ── Trust bar ────────────────────────────────────────────────────── */
#cockpit-trust-bar {
    height: 4;
    background: #201E25;
    border-bottom: tall #322F38;
    padding: 0 1;
}

/* ── Content switcher (middle band) ──────────────────────────────── */
#cockpit-switcher {
    height: 1fr;
    width: 1fr;
    background: #16151A;
}

/* ── Footer ──────────────────────────────────────────────────────── */
#cockpit-footer {
    height: 2;
    background: #201E25;
    border-top: tall #322F38;
    padding: 0 1;
}

/* ── CockpitTable internals ──────────────────────────────────────── */
#ct-inspector {
    width: 38;
    border-left: tall #322F38;
    background: #201E25;
    overflow-y: auto;
    padding: 1 2;
    display: none;
}

#ct-inspector.visible {
    display: block;
}

#ct-header {
    height: 2;
    color: #6E6A74;
    border-bottom: tall #322F38;
    padding: 0 1;
}

#ct-rows {
    height: 1fr;
    overflow-y: auto;
}

.ct-row {
    height: 1;
    text-wrap: nowrap;
    text-overflow: ellipsis;
    padding: 0 1;
}

.ct-row.selected {
    padding: 0 1 0 0;  /* The accent bar takes the first column. */
    background: rgba(255, 255, 255, 0.04);
}

#ct-footer {
    height: auto;
    border-top: tall #322F38;
    padding: 0 1;
    display: none;
    color: #6E6A74;
}

#ct-footer.visible {
    display: block;
}
"""


class CockpitApp(App[None]):
    """Self-contained host app for the Hachi Cockpit.

    Attributes:
        cockpit_data: The CockpitData facade shared across all views.
            CockpitScreen reads this via ``self.app.cockpit_data``.
        opening_notice: What the app says when it opens, if anything. A line that was
            printed before can't be read any more, because the app takes the whole screen.
    """

    TITLE = "hachi cockpit"
    SUB_TITLE = "you hold the leash"

    CSS = _COCKPIT_CSS

    def __init__(
        self,
        base_url: str | None = None,
        token: str | None = None,
        resume_session_id: str | None = None,
        when_leaving: Callable[[], None] = lambda: None,
    ) -> None:
        """Create the CockpitApp.

        Args:
            base_url: Gateway base URL. If None, runs in offline/placeholder mode.
            token: Optional bearer token for the gateway.
            resume_session_id: The saved conversation to show and carry on, if any.
            when_leaving: Called as soon as the app is about to close, before it stops the
                running turn. A gateway that ends with the app can start nothing new from then.
        """
        super().__init__()

        # Build data facade
        client = None
        if base_url is not None:
            try:
                from hachi.client.gateway import GatewayClient

                client = GatewayClient(base_url=base_url, token=token)
            except Exception:
                # Boundary: a client that can't be built must not stop the cockpit;
                # it runs offline on placeholder data instead.
                logging.getLogger(__name__).exception("building the gateway client failed")
                client = None

        self.cockpit_data: CockpitData = CockpitData(client)
        self.opening_notice = ""
        self._resume_session_id = resume_session_id
        self._ctrl_c_at = -math.inf
        self._leaves_when_ready = False
        self._when_leaving = when_leaving

    async def on_mount(self) -> None:
        """Register the hachi theme, push the cockpit screen, and load a saved conversation."""
        self.register_theme(HACHI_THEME)
        self.theme = HACHI_THEME.name
        await self.push_screen(CockpitScreen())
        if self.opening_notice:
            self.notify(self.opening_notice, severity="warning", timeout=_OPENING_NOTICE_SECONDS)
        self._leave_on_a_signal()
        if self._leaves_when_ready:
            self._start_leaving()
        chat = self._chat()
        if chat is not None and self._resume_session_id is not None:
            chat.resume(self.cockpit_data, self._resume_session_id)

    def leave_when_ready(self) -> None:
        """Close the app once it is up, for a signal that comes while it starts."""
        self._leaves_when_ready = True

    def _leave_on_a_signal(self) -> None:
        """Close the app as Ctrl+Q does when a program asks Hachi to stop.

        Ctrl+C on the keyboard is a key in this app, and sends no signal. An exception from a
        signal handler could end Textual's loop at a point where the app then never closes
        (BB-539).
        """
        if sys.platform != "win32" and threading.current_thread() is threading.main_thread():
            loop = asyncio.get_running_loop()
            for number in (signal.SIGINT, signal.SIGTERM):
                loop.add_signal_handler(number, self._start_leaving)

    async def action_quit(self) -> None:
        """Stop the running turn, then close the app."""
        self._start_leaving()

    def _start_leaving(self) -> None:
        self._when_leaving()
        self.run_worker(self._leave(), group="quit", exclusive=True)

    async def _leave(self) -> None:
        chat = self._chat()
        if chat is not None:
            if chat.is_working:
                self.notify("Stopping the task, then Hachi closes.")
            await chat.leave()
        self.exit()

    def action_help_quit(self) -> None:
        """Handle Ctrl+C: stop the turn, or clear the draft, or close on a second press."""
        chat = self._chat()
        done = chat.handle_ctrl_c() if chat is not None else ""
        now = time.monotonic()
        if done:
            self.notify(f"{done} Press Ctrl+Q to quit.")
        elif now - self._ctrl_c_at < _CTRL_C_SECONDS:
            self._start_leaving()
        else:
            self._ctrl_c_at = now
            self.notify("Press Ctrl+C again to quit, or Ctrl+Q at any time.")

    def _chat(self) -> ChatView | None:
        """Return the chat, which lives in the cockpit below any open window."""
        cockpits = (screen for screen in self.screen_stack if isinstance(screen, CockpitScreen))
        cockpit = next(cockpits, None)
        return cockpit.query_one(ChatView) if cockpit is not None else None
