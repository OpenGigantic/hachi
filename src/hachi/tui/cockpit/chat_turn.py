"""Run one chat turn's session boot and POST off the Textual main thread."""

from __future__ import annotations

import logging
import threading
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from functools import partial
from typing import TYPE_CHECKING, Protocol

from hachi.client.gateway import GatewayError
from hachi.core.events import BUDGET_UNENFORCED

if TYPE_CHECKING:
    from hachi.client.sse import RuntimeEvent
    from hachi.tui.cockpit.data import CockpitData
    from hachi.tui.cockpit.views.chat import ChatView

log = logging.getLogger(__name__)

Dispatch = Callable[..., object]

# A turn runs the whole agent loop, so the 15s metadata timeout is far too short.
TURN_TIMEOUT_SECONDS = 900.0


class TurnGateway(Protocol):
    """The two gateway calls a chat turn needs."""

    def start_session(self) -> str | None:
        """Create a chat session and return its id, or None when the gateway gives none."""

    def send(self, session_id: str, text: str, timeout: float | None = None) -> dict[str, object]:
        """POST one prompt and return the gateway response."""


@dataclass(frozen=True, slots=True)
class TurnCallbacks:
    """The UI-thread callbacks one chat turn reports through."""

    dispatch: Dispatch
    on_session: Callable[[str], None]
    on_result: Callable[[dict[str, object]], None]
    on_error: Callable[[GatewayError], None]


def run_chat_turn(
    data: TurnGateway,
    session_id: str | None,
    text: str,
    *,
    timeout: float,
    callbacks: TurnCallbacks,
) -> None:
    """Boot a session if needed, send *text*, and report back on the UI thread."""
    try:
        resolved_session = session_id or data.start_session()
        if resolved_session is None:
            raise GatewayError("Could not start a session with the gateway.")
        callbacks.dispatch(callbacks.on_session, resolved_session)
        result = data.send(resolved_session, text, timeout=timeout)
        callbacks.dispatch(callbacks.on_result, result)
    except GatewayError as exc:
        callbacks.dispatch(callbacks.on_error, exc)
    except Exception:
        # Boundary: this runs on the Textual worker thread, so one bad turn
        # must not take down the TUI.
        log.exception("chat send failed on an unexpected error")
        callbacks.dispatch(callbacks.on_error, GatewayError("Unexpected chat error."))


def send_thread_worker(host: ChatView, text: str) -> None:
    """Run one prompt turn for *host* on a worker thread."""
    data = host._data
    if data is None:
        return
    run_chat_turn(
        data,
        host._session_id,
        text,
        timeout=TURN_TIMEOUT_SECONDS,
        callbacks=TurnCallbacks(
            dispatch=host.app.call_from_thread,
            on_session=host._begin_live_turn,
            on_result=host._on_send_result,
            on_error=host._show_send_error,
        ),
    )


def begin_live_turn(host: ChatView, session_id: str) -> None:
    """Record the session, seed the streaming reply, and open the SSE stream."""
    host._session_id = session_id
    host._reply_text_seen = False
    host._messages.append(host._msg("hachi", "", is_streaming=True))
    host._render_transcript()
    host._stop.set()  # The last turn's stream doesn't end by itself.
    host._stop = threading.Event()
    host._stream_worker = host.run_worker(host._stream_thread_worker, thread=True, exclusive=True)


def on_send_result(host: ChatView, result: dict[str, object]) -> None:
    """Show the answer to the POST when the stream has shown nothing of the turn."""
    text = str(result.get("notice") or result.get("response") or "")
    if host._reply_text_seen or not text:
        return
    host._append_to_streaming_line(text)
    host._finalize_streaming_line()
    host._stop.set()


def end_reply(host: ChatView, payload: Mapping[str, object]) -> None:
    """Finish the reply line, and say why when the turn ended without an answer."""
    notice = payload.get("notice")
    if notice and any(m.is_streaming for m in host._messages):
        _add_paragraph(host, str(notice))
    host._finalize_streaming_line()
    host._stop.set()


def show_send_error(host: ChatView, exc: GatewayError) -> None:
    """Show why the prompt was rejected, or why its turn failed."""
    failure = "Could not finish" if host._reply_text_seen else "Could not send"
    _add_paragraph(host, f"{failure}: {exc}")
    host._finalize_streaming_line()
    host._stop.set()


def stop_turn(host: ChatView) -> None:
    """Stop the running turn in the gateway, which then ends it like any other (BB-375)."""
    data, session_id = host._data, host._session_id
    if data is None or session_id is None or not any(m.is_streaming for m in host._messages):
        host._stop.set()
        host._finalize_streaming_line()
        return
    host.run_worker(partial(_send_stop, host, data, session_id), thread=True, group="stop")


def _send_stop(host: ChatView, data: CockpitData, session_id: str) -> None:
    """Send the Stop on a worker thread, and say so when it didn't work."""
    try:
        data.interrupt(session_id)
    except GatewayError as exc:
        host.app.call_from_thread(_show_warning, host, f"Could not stop the task: {exc}")


def _show_warning(host: ChatView, message: str) -> None:
    host._messages.append(host._msg("tool", f"⚠ {message}"))
    host._render_transcript()


def _add_paragraph(host: ChatView, text: str) -> None:
    """Add *text* to the reply in progress, or start one with it."""
    host._append_to_streaming_line(f"\n\n{text}" if host._reply_text_seen else text)


def show_budget_notice(host: ChatView, event: RuntimeEvent) -> None:
    """Warn that a dollar cap can't stop spending on this model, and ignore any other event."""
    message = event.payload.get("message")
    if event.event_type == BUDGET_UNENFORCED and isinstance(message, str) and message:
        _show_warning(host, message)
