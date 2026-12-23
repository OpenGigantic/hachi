"""ChatView: full-altitude chat focus view with live gateway streaming.

Faithful recreation of the Chat (focus) panel from the Hachi Cockpit design
(the Chat focus section of Hachi Cockpit.dc.html), wired to the live gateway via
REST + SSE.

Layout:
  Horizontal
  ├── Vertical (flex:1): transcript pane + composer
  │     ├── transcript (a Static that scrolls)
  │     └── composer row: glyph Static + Composer
  └── right-rail Static (300-cell wide): plan + context + approval card

Live behavior:
  1. On first send (if is_live), calls cockpit_data.start_session() once.
  2. Appends the user line, clears the composer, calls cockpit_data.send().
  3. Spins a thread worker that calls cockpit_data.stream() and marshals
     events back via self.app.call_from_thread(_apply_event).
  4. Offline / error path falls back to the local-echo stub (no crash).

Hooks:
  activate_selected(): focuses the composer widget.
"""

from __future__ import annotations

import asyncio
import logging
import threading
from functools import partial
from typing import TYPE_CHECKING, ClassVar

from rich.text import Text
from textual.containers import Horizontal, Vertical, VerticalScroll
from textual.widgets import Static
from textual.worker import Worker, get_current_worker

from hachi.client.gateway import GatewayError
from hachi.core.display import EMPTY_VALUE
from hachi.tui.cockpit import chat_turn
from hachi.tui.cockpit.base import CockpitView
from hachi.tui.cockpit.chat_history import read_history, resume_thread_worker
from hachi.tui.cockpit.composer import Composer
from hachi.tui.cockpit.transcript import Transcript, render_messages
from hachi.tui.cockpit.transcript import TranscriptMessage as _TranscriptMessage
from hachi.tui.theme import BORDER_MUTED, BRAND, FOREGROUND, MUTED, NAVY, SURFACE

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence

    from textual import events
    from textual.app import ComposeResult
    from textual.widget import Widget

    from hachi.client.sse import RuntimeEvent
    from hachi.tui.cockpit.approval import ApprovalModal
    from hachi.tui.cockpit.data import CockpitData

log = logging.getLogger(__name__)

_DIM = "#6E6A74"

# Below this many columns the right rail hides and the transcript takes the
# full width, which keeps the composer readable at 80x24 (design spec,
# "Accessibility & responsiveness").
_RAIL_BREAKPOINT = 90

# How long to wait for a stopped turn before the app closes, and how often to look.
_LEAVE_SECONDS = 15.0
_LEAVE_STEP = 0.05

# Starter prompts for the first-run empty state. They name work Hachi can do,
# so a new user has somewhere to begin (design spec, "Chat workspace").
_STARTER_PROMPTS: tuple[str, ...] = (
    "research a company and summarize it",
    "triage my inbox and flag what needs a reply",
    "watch a repo for new releases",
)


class ChatView(CockpitView):
    """Chat / focus-mode view with live gateway streaming.

    Scrollable transcript on the left (you ▸ in navy, hachi ▸ in brand red),
    a right rail with plan checklist + context block + approval card, and a
    focusable composer pinned at the bottom of the transcript column.

    Data sources: ``CockpitData.config()``, ``CockpitData.sessions()``.

    Live streaming:
        A Textual thread worker iterates ``CockpitData.stream()`` and marshals
        each ``RuntimeEvent`` back to the main thread via
        ``self.app.call_from_thread(_apply_event)``.

    Hooks:
        activate_selected(): focuses the composer.
    """

    view_id: ClassVar[str] = "chat"

    DEFAULT_CSS = f"""
    ChatView {{
        height: 1fr;
        width: 1fr;
        background: $background;
    }}
    ChatView > Horizontal {{
        height: 1fr;
        width: 1fr;
    }}
    ChatView > Horizontal > Vertical {{
        height: 1fr;
        width: 1fr;
    }}
    ChatView #chat-scroll {{
        height: 1fr;
        width: 1fr;
        background: $background;
    }}
    ChatView #chat-transcript {{
        height: auto;
        min-height: 100%;
        width: 1fr;
        padding: 1 2;
    }}
    ChatView #chat-composer-row {{
        height: auto;
        width: 1fr;
        background: {SURFACE};
        border-top: solid {BORDER_MUTED};
        padding: 0 1;
    }}
    ChatView #chat-composer-row:focus-within {{
        border-top: solid {BRAND};
    }}
    ChatView #chat-prompt-glyph {{
        width: 2;
        height: 1;
        padding: 0;
    }}
    ChatView #chat-rail {{
        width: 34;
        height: 1fr;
        border-left: solid {BORDER_MUTED};
        background: $background;
        padding: 1 2;
        overflow: auto;
    }}
    ChatView.narrow #chat-rail {{
        display: none;
    }}
    """

    def __init__(
        self,
        *children: Widget,
        name: str | None = None,
        id: str | None = None,
        classes: str | None = None,
        disabled: bool = False,
        markup: bool = True,
    ) -> None:
        super().__init__(
            *children, name=name, id=id, classes=classes, disabled=disabled, markup=markup
        )
        self._data: CockpitData | None = None

        # Live session state
        self._session_id: str | None = None
        self._last_seq: int = 0
        self._stop = threading.Event()
        self._stream_worker: Worker[None] | None = None
        self._sending = threading.Lock()  # One message at a time, in the order they were typed.
        self._turns = chat_turn.ConversationTurns()

        # In-memory transcript. It starts empty: a first run shows the empty
        # state and starter prompts instead of a fabricated conversation.
        self._approval: ApprovalModal | None = None  # The request that waits, on top.
        self._transcript = Transcript()
        self._messages: list[_TranscriptMessage] = self._transcript.messages

    def compose(self) -> ComposeResult:
        """Build the split layout: transcript+composer | right rail."""
        with Horizontal():
            with Vertical():
                with VerticalScroll(id="chat-scroll", can_focus=False):
                    yield Static("", id="chat-transcript")
                with Horizontal(id="chat-composer-row"):
                    yield Static(
                        f"[{BRAND}]▸[/{BRAND}]",
                        id="chat-prompt-glyph",
                        markup=True,
                    )
                    yield Composer(id="chat-composer")
            yield Static("", id="chat-rail")

    def on_mount(self) -> None:
        """Reset stop event on (re)mount, and follow the end of the transcript."""
        self._stop = threading.Event()
        self.query_one("#chat-scroll", VerticalScroll).anchor()

    def on_resize(self, event: events.Resize) -> None:
        """Drop the right rail on terminals narrower than the inspector breakpoint."""
        self.set_class(event.size.width < _RAIL_BREAKPOINT, "narrow")

    def on_unmount(self) -> None:
        """Cancel any active stream worker on unmount."""
        self._stop.set()

    def on_composer_submitted(self, event: Composer.Submitted) -> None:
        """Send what was written, and show the end of the transcript."""
        self._on_composer_submit(event.text)
        self.scroll_transcript("end")

    def on_composer_scrolled(self, event: Composer.Scrolled) -> None:
        """Scroll the transcript while the composer keeps the focus."""
        self.scroll_transcript(event.key)

    def scroll_transcript(self, key: str) -> None:
        """Scroll the transcript the way *key* says: a page, or to its start or end.

        The transcript follows new text while its end is in view.
        """
        pane = self.query_one("#chat-scroll", VerticalScroll)
        if key == "pageup":
            pane.scroll_page_up(animate=False)
        elif key == "pagedown":
            pane.scroll_page_down(animate=False)
        elif key == "home":
            pane.scroll_home(animate=False)
        else:
            pane.anchor()

    def on_key(self, event: events.Key) -> None:
        """Handle Escape, unless the screen should."""
        if event.key == "escape" and self.handle_escape():
            event.stop()

    def handle_escape(self) -> bool:
        """Stop the running turn, or keep a draft from being lost.

        Returns:
            False when there is neither, so Escape can turn the shortcuts on.
        """
        if self._turns.open_turns():
            self._interrupt_stream()
            return True
        return bool(self.query_one(Composer).text)

    def handle_ctrl_c(self) -> str:
        """Stop the running turn, or clear the draft.

        Returns:
            What it did, or nothing when there was neither.
        """
        composer = self.query_one(Composer)
        if self._turns.open_turns():
            self._interrupt_stream()
            return "Stopping the task."
        if composer.text:
            composer.value = ""
            return "Cleared the message."
        return ""

    @property
    def is_working(self) -> bool:
        """Whether a message still waits for the gateway."""
        return not self._turns.are_answered()

    async def leave(self) -> None:
        """Stop the running turn, and return once the gateway has ended it and saved it.

        That takes about a second. A turn that connects to its model or summarizes a long
        conversation can take longer, and one that never answers is given up.
        """
        if self.is_working:
            self._interrupt_stream()
        for _ in range(int(_LEAVE_SECONDS / _LEAVE_STEP)):
            if not self.is_working:
                break
            await asyncio.sleep(_LEAVE_STEP)
        self._stop.set()

    def write(self, text: str) -> None:
        """Put *text* into the composer and focus it."""
        self.query_one(Composer).write(text)

    def populate(self, data: CockpitData) -> None:
        """Render the transcript and right rail with live config/session data."""
        self._data = data
        self._render_transcript()
        self._render_rail()

    def resume(self, data: CockpitData, saved_id: str) -> None:
        """Show the messages of a saved conversation, and carry it on.

        Args:
            data: Reads the messages.
            saved_id: The id of the conversation in the session store.
        """
        # Taken here, so a message typed before the history arrives waits for it.
        self._sending.acquire()
        self.run_worker(
            partial(resume_thread_worker, self, data, saved_id), thread=True, group="resume"
        )

    def carry_on(self, session_id: str, events: Sequence[RuntimeEvent]) -> None:
        """Put the saved messages above the transcript, and send new ones to their session."""
        self._session_id = session_id
        self._last_seq = events[-1].sequence if events else 0
        self._messages[:0] = read_history(events)
        self._render_transcript()

    # ------------------------------------------------------------------
    # Hook
    # ------------------------------------------------------------------

    def activate_selected(self) -> None:
        """Focus the composer (called by the screen on Enter)."""
        self.query_one(Composer).focus()

    # ------------------------------------------------------------------
    # Submit
    # ------------------------------------------------------------------

    def _on_composer_submit(self, text: str) -> None:
        """Append the user message, then send and stream it on worker threads.

        The session boot, the POST, and the SSE stream all run off the Textual
        main thread so a slow turn cannot freeze the UI.
        """
        stripped = text.strip()
        if not stripped:
            return

        data = self._data
        if data is None or not data.is_live:
            # Offline / demo mode: local echo stub
            self._transcript.add("you", stripped)
            self._transcript.add("hachi", "Got it. Working on that now.")
            self._render_transcript()
            return

        chat_turn.begin_turn(self, stripped)

    # ------------------------------------------------------------------
    # Stream worker (thread)
    # ------------------------------------------------------------------

    def _stream_thread_worker(self) -> None:
        """Thread worker: iterate the SSE stream and push events to the main thread.

        Runs inside a Textual thread worker.  All UI mutations go through
        ``self.app.call_from_thread`` to stay on the main thread.
        """
        worker = get_current_worker()
        data = self._data
        session_id = self._session_id

        stop = self._stop

        if data is None or session_id is None:
            return

        try:
            for ev in data.stream(session_id, after=self._last_seq, stop_event=stop):
                if worker.is_cancelled or stop.is_set():
                    break
                self._last_seq = max(self._last_seq, ev.sequence)
                self.app.call_from_thread(self._apply_event, ev)
        except GatewayError:
            # Stream errors (no LLM key, network, etc.): degrade gracefully
            self.app.call_from_thread(chat_turn.on_stream_error, self)
        except Exception:
            # Boundary: the stream worker's thread, so a bad event ends the reply, not the TUI.
            log.exception("chat stream failed on an unexpected error")
            self.app.call_from_thread(chat_turn.on_stream_error, self)

    # ------------------------------------------------------------------
    # Event application (main thread via call_from_thread)
    # ------------------------------------------------------------------

    def _apply_event(self, ev: RuntimeEvent) -> None:
        """Show one event of the stream, if it belongs to one of this chat's turns.

        Called on the Textual main thread via ``app.call_from_thread``.
        """
        chat_turn.apply_event(self, ev)

    def _handle_permission_event(self, payload: Mapping[str, object]) -> None:
        """Push the leash modal if the payload carries a request_id.

        The ``permission.requested`` payload (from hachi/core/security/_approvals.py) always
        carries ``request_id``, ``operation``, ``tool``, ``target``, ``reason``,
        and ``policy_summary``, as emitted by ``RegistryApprover.require()`` in
        hachi/core/security/_approvals.py.
        """
        request_id = str(payload.get("request_id") or "")

        if not request_id:
            # The payload did not carry request_id, so the modal can't be wired.
            # Degrade gracefully: show an inline card so the user is not blocked.
            op = str(payload.get("operation") or "action")
            tool = str(payload.get("tool") or "?")
            self._transcript.add(
                "tool", f"⚠ approval needed: {op} → {tool}  (no request_id in event payload)"
            )
            return

        # Build an Approval model from the event payload
        from hachi.client.models import Approval

        approval = Approval.from_api(
            {
                "request_id": request_id,
                "operation": payload.get("operation") or "action",
                "tool": payload.get("tool") or "",
                "target": payload.get("target") or "",
                "reason": payload.get("reason") or "Hachi needs this to continue",
                "policy_summary": payload.get("policy_summary") or "asks first",
            }
        )

        # Imported here: screen.py imports this module through the view registry.
        from hachi.tui.cockpit.approval import ApprovalModal
        from hachi.tui.cockpit.screen import CockpitScreen

        # Decide through this view's own screen, the cockpit, even under an overlay (BB-186).
        if isinstance(self.screen, CockpitScreen):
            self._approval = ApprovalModal(approval, self.screen)
            self.app.push_screen(self._approval)
            return
        # Outside the cockpit there is no screen to decide through: show inline card
        card = f"⚠ approval needed: {approval.op} → {approval.action}"
        self._transcript.add("tool", card)

    def close_approval(self, request_id: str) -> None:
        """Take the approval window away when its request was decided elsewhere."""
        modal = self._approval
        if modal is not None and modal.request_id == request_id and modal.is_active:
            modal.dismiss()

    def _interrupt_stream(self) -> None:
        """Stop the running turn."""
        chat_turn.stop_turn(self)

    # ------------------------------------------------------------------
    # Transcript renderer
    # ------------------------------------------------------------------

    def _render_transcript(self) -> None:
        """Re-build the transcript Static from the in-memory message list."""
        text = render_messages(self._messages)
        if not self._messages:
            self._render_empty_state(text)
        # An answer can arrive while the app closes, when the transcript is gone already.
        for pane in self.query("#chat-scroll").results(VerticalScroll):
            if pane.is_vertical_scroll_end:  # Scrolling down at the end lets go of it.
                pane.anchor()
            pane.query_one("#chat-transcript", Static).update(text)

    def _render_empty_state(self, t: Text) -> None:
        """Render the first-run greeting and starter prompts into *t*."""
        t.append("hachi ▸ ", style=BRAND)
        t.append("ready when you are\n\n", style=FOREGROUND)
        t.append("start with a prompt, or write your own\n", style=_DIM)
        for prompt in _STARTER_PROMPTS:
            t.append("  ▸ ", style=BRAND)
            t.append(f"{prompt}\n", style=MUTED)
        t.append("\n↵ send · / commands · ⌃K palette · ⌃O cockpit\n", style=_DIM)

    # ------------------------------------------------------------------
    # Right rail
    # ------------------------------------------------------------------

    def _render_rail(self) -> None:
        """Build the right-rail content from live config + session data."""
        t = Text()

        # No plan section: nothing emits a per-turn plan yet (BB-60), so the
        # rail shows only the context and approval data Hachi really has.
        t.append("context\n", style=_DIM)
        cfg = self._data.config() if self._data else None
        sessions = self._data.sessions(limit=1) if self._data else []
        sess = sessions[0] if sessions else None

        # Prefer the live session we created; fall back to sessions list
        active_sid = self._session_id or (sess.id if sess else None)
        turns = sess.turns if sess else 0

        model_name = cfg.model if cfg else EMPTY_VALUE
        sess_id_display = (active_sid[:6] if active_sid else EMPTY_VALUE).upper()

        total_cost = 0.0
        if self._data:
            sp = self._data.spend()
            total_cost = sum(m.cost for m in sp.models)
        in_total = 0
        if self._data:
            sp2 = self._data.spend()
            in_total = sum(tr.in_t for tr in sp2.turns)

        t.append("model   ", style=_DIM)
        t.append(f"{model_name}\n", style=MUTED)

        t.append("tokens  ", style=_DIM)
        tok_k = f"{in_total // 1000}k" if in_total >= 1000 else str(in_total)
        t.append(f"{tok_k}\n", style=MUTED)

        t.append("spend   ", style=_DIM)
        t.append(f"${total_cost:.2f}\n", style=MUTED)

        t.append("session ", style=_DIM)
        t.append(f"0x{sess_id_display[:4]} · t{turns}\n", style=MUTED)

        t.append("\n")
        t.append("─" * 28 + "\n", style=BORDER_MUTED)

        # Approval card: reflects CockpitData.approvals() (real pending
        # approvals when live, representative placeholder data offline).
        # Never hardcode it regardless of actual state; see BB-60.
        approvals = self._data.approvals() if self._data else []
        if approvals:
            first = approvals[0]
            count = len(approvals)
            noun = "approval" if count == 1 else "approvals"
            detail = first.touches[0] if first.touches else first.scope
            t.append(f"⚠ {count} {noun} waiting\n", style=BRAND)
            t.append(f"{first.request} ({detail})\n", style=MUTED)
            t.append("[a] review now", style=NAVY)
        else:
            t.append("✓ no approvals waiting\n", style=MUTED)

        self.query_one("#chat-rail", Static).update(t)
