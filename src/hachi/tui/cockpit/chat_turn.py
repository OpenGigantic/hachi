"""Run chat turns off the Textual main thread, and put what happens in them on the screen.

Two workers serve a chat. One sends a message and waits for its answer. The other reads
the conversation's events while a turn is open. Every event names its turn, so what the
gateway replays of an earlier turn, or tells about another client's, never becomes part
of an answer it doesn't belong to.
"""

from __future__ import annotations

import logging
import threading
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from functools import partial
from http import HTTPStatus
from typing import TYPE_CHECKING, Protocol

from hachi.client.gateway import GatewayError
from hachi.core.agent import TurnOutcome
from hachi.core.events import (
    BUDGET_UNENFORCED,
    PERMISSION_DECIDED,
    PERMISSION_REQUESTED,
    SESSION_CHAT_COMPLETED,
    SESSION_CHAT_FAILED,
    SESSION_CHAT_STARTED,
    TEXT_STREAM,
    TOOL_CALL_COMPLETED,
    TOOL_CALL_STARTED,
)
from hachi.tui.cockpit.transcript import ChatTurn

if TYPE_CHECKING:
    from hachi.client.sse import RuntimeEvent
    from hachi.tui.cockpit.data import CockpitData
    from hachi.tui.cockpit.views.chat import ChatView

log = logging.getLogger(__name__)

Dispatch = Callable[..., object]

# A turn runs the whole agent loop, so the 15s metadata timeout is far too short.
TURN_TIMEOUT_SECONDS = 900.0

# How long the last events of an answered turn may take. The gateway sends them at once.
_LAST_EVENTS_SECONDS = 2.0

# How long a stop may take before it is sent again. The gateway drops one that arrives
# just before the turn starts.
_STOP_SECONDS = 1.0

_NO_REPLY = "(stream ended, no reply)"
_GOES_ON = "The saved conversation can't be added to, so this goes on in a new one."
_WITHDRAWN = "The message was not sent, because you stopped it."


@dataclass(frozen=True, slots=True)
class Prompt:
    """A message to send, and the key that its turn is recognized by."""

    text: str
    request_id: str


class TurnGateway(Protocol):
    """The two gateway calls a chat turn needs."""

    def start_session(self) -> str | None:
        """Create a chat session and return its id, or None when the gateway gives none."""

    def send(
        self,
        session_id: str,
        text: str,
        timeout: float | None = None,
        request_id: str | None = None,
    ) -> dict[str, object]:
        """POST one prompt and return the gateway response."""


@dataclass(frozen=True, slots=True)
class TurnCallbacks:
    """The UI-thread callbacks one chat turn reports through.

    ``on_session`` returns whether the message should still be sent.
    """

    dispatch: Dispatch
    on_session: Callable[[str], bool]
    on_result: Callable[[dict[str, object]], None]
    on_error: Callable[[GatewayError], None]


class ConversationTurns:
    """The turns of one conversation, and which of them an event belongs to."""

    def __init__(self) -> None:
        self._turns: list[ChatTurn] = []

    def begin(self) -> ChatTurn:
        """Return a new turn for a message that is about to be sent."""
        turn = ChatTurn()
        self._turns.append(turn)
        return turn

    def open_turns(self) -> list[ChatTurn]:
        """Return the turns that still run or wait."""
        return [turn for turn in self._turns if not turn.is_ended]

    def are_answered(self) -> bool:
        """Return whether no request waits for the gateway."""
        return all(turn.answered.is_set() for turn in self._turns)

    def owner_of(self, event: RuntimeEvent) -> ChatTurn | None:
        """Return the turn that *event* belongs to, or None if this chat didn't start it.

        A gateway that doesn't name turns sends events without a turn id. They belong to
        the latest message.
        """
        if event.event_type == SESSION_CHAT_STARTED:
            key = event.payload.get("request_id")
            for turn in self._turns:
                if turn.request_id == key:
                    turn.turn_id = event.turn_id
        if event.turn_id is not None:
            return next((t for t in self._turns if t.turn_id == event.turn_id), None)
        if not self._turns:  # Nothing was sent here, so no request waits for an answer.
            self.begin().answered.set()
        latest = self._turns[-1]
        return latest if latest.turn_id is None else None


def run_chat_turn(
    data: TurnGateway,
    session_id: str | None,
    prompt: Prompt,
    *,
    timeout: float,
    callbacks: TurnCallbacks,
) -> None:
    """Boot a session if needed, send *prompt*, and report back on the UI thread."""

    def _send_to(existing: str | None) -> None:
        resolved_session = existing or data.start_session()
        if resolved_session is None:
            raise GatewayError("Could not start a session with the gateway.")
        if not callbacks.dispatch(callbacks.on_session, resolved_session):
            callbacks.dispatch(callbacks.on_result, {"notice": _WITHDRAWN})
            return
        result = data.send(
            resolved_session, prompt.text, timeout=timeout, request_id=prompt.request_id
        )
        callbacks.dispatch(callbacks.on_result, result)

    try:
        try:
            _send_to(session_id)
        except GatewayError as exc:
            if session_id is None or exc.status_code != HTTPStatus.GONE:
                raise
            _send_to(None)  # The gateway keeps the conversation, but can't add to it.
    except GatewayError as exc:
        callbacks.dispatch(callbacks.on_error, exc)
    except Exception:
        # Boundary: this runs on the Textual worker thread, so one bad turn
        # must not take down the TUI.
        log.exception("chat send failed on an unexpected error")
        callbacks.dispatch(callbacks.on_error, GatewayError("Unexpected chat error."))


def begin_turn(host: ChatView, text: str) -> None:
    """Show *text* and an empty reply below it, and send it on a worker thread."""
    turn = host._turns.begin()
    host._transcript.add("you", text)
    host._transcript.open_reply(turn)
    host._render_transcript()
    host.run_worker(partial(_send_thread_worker, host, turn, text), thread=True, group="send")


def _send_thread_worker(host: ChatView, turn: ChatTurn, text: str) -> None:
    """Send one message on a worker thread, after the ones before it were answered."""
    data = host._data
    if data is None:
        return
    dispatch = host.app.call_from_thread
    try:
        with host._sending:
            if turn.is_withdrawn:
                dispatch(_on_send_result, host, turn, {"notice": _WITHDRAWN})
                return
            run_chat_turn(
                data,
                host._session_id,
                Prompt(text, turn.request_id),
                timeout=TURN_TIMEOUT_SECONDS,
                callbacks=TurnCallbacks(
                    dispatch=dispatch,
                    on_session=partial(_begin_live_turn, host, turn),
                    on_result=partial(_on_send_result, host, turn),
                    on_error=partial(_show_send_error, host, turn),
                ),
            )
    finally:
        turn.answered.set()


def _begin_live_turn(host: ChatView, turn: ChatTurn, session_id: str) -> bool:
    """Record the session, and read its events unless a stream does that already.

    Returns:
        False when the person stopped the turn while the session started.
    """
    if host._session_id not in (None, session_id):
        host._stop.set()
        host._last_seq = 0
        host._transcript.add_card(turn, _GOES_ON)
    host._session_id = session_id
    if turn.is_withdrawn:
        return False
    worker = host._stream_worker
    if worker is None or worker.is_finished or host._stop.is_set():
        host._stop = threading.Event()
        host._stream_worker = host.run_worker(
            host._stream_thread_worker, thread=True, exclusive=True
        )
    return True


def apply_event(host: ChatView, event: RuntimeEvent) -> None:
    """Show what *event* says about one of this chat's turns, and ignore any other event."""
    turn = host._turns.owner_of(event)
    show = _SHOW.get(event.event_type)
    if turn is None or show is None:
        return
    show(host, turn, event.payload)
    host._render_transcript()


def _show_text(host: ChatView, turn: ChatTurn, payload: Mapping[str, object]) -> None:
    text = str(payload.get("text") or "")
    if text and not turn.has_final_text and not turn.is_ended:
        host._transcript.add_text(turn, text)


def _show_tool_started(host: ChatView, turn: ChatTurn, payload: Mapping[str, object]) -> None:
    if not turn.is_ended:
        details = payload.get("input")
        host._transcript.start_tool(turn, _tool_name(payload), str(details) if details else "")


def _show_tool_completed(host: ChatView, turn: ChatTurn, payload: Mapping[str, object]) -> None:
    if not turn.is_ended:
        preview = str(payload.get("result_preview") or "")
        host._transcript.finish_tool(turn, _tool_name(payload), preview)


def _tool_name(payload: Mapping[str, object]) -> str:
    return str(payload.get("name") or "?")


def _ask_for_approval(host: ChatView, turn: ChatTurn, payload: Mapping[str, object]) -> None:
    if not turn.is_ended and not turn.has_final_text:
        host._handle_permission_event(payload)
        host.refresh_rail()


def _close_approval(host: ChatView, _turn: ChatTurn, payload: Mapping[str, object]) -> None:
    host.close_approval(str(payload.get("request_id") or ""))
    host.refresh_rail()


def _show_budget_notice(host: ChatView, turn: ChatTurn, payload: Mapping[str, object]) -> None:
    """Warn that a dollar cap can't stop spending on this model."""
    message = payload.get("message")
    if isinstance(message, str) and message and not turn.is_ended:
        host._transcript.add_card(turn, f"⚠ {message}")


def _end_turn(host: ChatView, turn: ChatTurn, payload: Mapping[str, object]) -> None:
    """Finish the turn, and say why when it ended without an answer."""
    turn.is_over = True
    _drop_declined(host, turn, payload)
    _show_notice(host, turn, str(payload.get("notice") or ""))
    host._transcript.close(turn)
    host.refresh_rail()
    _stop_reading(host)


def _expect_error(host: ChatView, turn: ChatTurn, _payload: Mapping[str, object]) -> None:
    """Note that nothing more happens in a failed turn. The answer to the POST says why."""
    turn.is_over = True
    _stop_reading(host)


_SHOW: dict[str, Callable[[ChatView, ChatTurn, Mapping[str, object]], None]] = {
    TEXT_STREAM: _show_text,
    TOOL_CALL_STARTED: _show_tool_started,
    TOOL_CALL_COMPLETED: _show_tool_completed,
    PERMISSION_REQUESTED: _ask_for_approval,
    PERMISSION_DECIDED: _close_approval,
    BUDGET_UNENFORCED: _show_budget_notice,
    SESSION_CHAT_COMPLETED: _end_turn,
    SESSION_CHAT_FAILED: _expect_error,
}


def _on_send_result(host: ChatView, turn: ChatTurn, result: dict[str, object]) -> None:
    """Take the answer to the POST as the turn's text, and wait for the turn's last events."""
    turn.answered.set()
    turn_id = result.get("turn_id")
    if isinstance(turn_id, str):
        turn.turn_id = turn_id
    notice, answer = str(result.get("notice") or ""), str(result.get("response") or "")
    if answer and not notice:
        host._transcript.finish_text(turn, answer, is_whole=turn.is_over)
        turn.has_final_text = True
        host._render_transcript()
    _drop_declined(host, turn, result)
    has_events_to_come = turn.turn_id is not None or not (notice or answer)
    if turn.is_over or not has_events_to_come:
        _settle(host, turn, notice)
    else:
        host.set_timer(_LAST_EVENTS_SECONDS, partial(_settle, host, turn, notice))


def _settle(host: ChatView, turn: ChatTurn, notice: str) -> None:
    """Finish an answered turn, whether or not its last events arrived."""
    _show_notice(host, turn, notice)
    if not host._transcript.has_text(turn):
        host._transcript.add_text(turn, _NO_REPLY)
    host._transcript.close(turn)
    host._render_transcript()
    host.refresh_rail()
    _stop_reading(host)


def _drop_declined(host: ChatView, turn: ChatTurn, ending: Mapping[str, object]) -> None:
    """Take back what the model wrote before it declined, which isn't an answer (BB-650)."""
    if ending.get("outcome") == TurnOutcome.DECLINED and not turn.notice:
        host._transcript.drop_text(turn)


def _show_notice(host: ChatView, turn: ChatTurn, notice: str) -> None:
    """Say once why there is no whole answer."""
    if notice and not turn.notice:
        turn.notice = notice
        host._transcript.add_paragraph(turn, notice)


def _show_send_error(host: ChatView, turn: ChatTurn, exc: GatewayError) -> None:
    """Show why the prompt was rejected, or why its turn failed."""
    failure = "Could not finish" if host._transcript.has_text(turn) else "Could not send"
    host._transcript.add_paragraph(turn, f"{failure}: {exc}")
    _settle(host, turn, "")


def on_stream_error(host: ChatView) -> None:
    """Expect no more events of the open turns, because the stream failed."""
    for turn in host._turns.open_turns():
        turn.is_over = True
        if turn.answered.is_set():
            _settle(host, turn, "")


def _stop_reading(host: ChatView) -> None:
    """End the stream when no turn is open that has events to come."""
    open_turns = host._turns.open_turns()
    if all(turn.is_over for turn in open_turns):
        host._stop.set()
    if not open_turns:
        host._transcript.stop_carets()


def stop_turn(host: ChatView) -> None:
    """Stop the running turn in the gateway, which then ends it like any other (BB-375).

    A message that waits for its turn is not sent.
    """
    turns = host._turns.open_turns()
    if not turns:
        host._stop.set()
        return
    for turn in turns:
        turn.is_withdrawn = True
    data = host._data
    if data is not None:
        host.run_worker(partial(_send_stop, host, data, turns[0]), thread=True, group="stop")


def _send_stop(host: ChatView, data: CockpitData, turn: ChatTurn) -> None:
    """Send the Stop on a worker thread until the turn ends, and say so when that fails."""
    try:
        while not turn.answered.is_set():
            if host._session_id is not None:
                data.interrupt(host._session_id)
            turn.answered.wait(_STOP_SECONDS)
    except GatewayError as exc:
        host.app.call_from_thread(show_warning, host, f"Could not stop the task: {exc}")


def show_warning(host: ChatView, message: str) -> None:
    """Add a warning at the end of the transcript."""
    host._transcript.add("tool", f"⚠ {message}")
    host._render_transcript()
