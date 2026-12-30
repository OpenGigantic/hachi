"""Show a saved conversation again when a person carries it on."""

from __future__ import annotations

from typing import TYPE_CHECKING

from hachi.client.gateway import GatewayError
from hachi.core.events import SESSION_CHAT_COMPLETED, TEXT_STREAM, TOOL_CALL_COMPLETED
from hachi.tui.cockpit.chat_turn import show_warning
from hachi.tui.cockpit.transcript import ChatTurn, Transcript, TranscriptMessage

if TYPE_CHECKING:
    from collections.abc import Sequence

    from hachi.client.sse import RuntimeEvent
    from hachi.tui.cockpit.data import CockpitData
    from hachi.tui.cockpit.views.chat import ChatView

# The gateway starts each message of a saved conversation with this event.
_SAVED_MESSAGE = "session.turn.started"

# How many turns to show. The whole transcript is drawn again when text arrives.
_SHOWN_TURNS = 50


def read_history(events: Sequence[RuntimeEvent]) -> list[TranscriptMessage]:
    """Return the transcript lines of a saved conversation.

    Args:
        events: The conversation's events, as ``GET /sessions/{id}/events`` gives them.
    """
    starts = [i for i, event in enumerate(events) if event.event_type == _SAVED_MESSAGE]
    transcript, turn = Transcript(), ChatTurn()
    if len(starts) > _SHOWN_TURNS:
        events = events[starts[-_SHOWN_TURNS] :]
        hidden = len(starts) - _SHOWN_TURNS
        transcript.add("note", f"… {hidden} earlier messages and their answers")
    for event in events:
        payload = event.payload
        if event.event_type == _SAVED_MESSAGE:
            transcript.close(turn)
            turn = ChatTurn()
            transcript.add("you", str(payload.get("user_text") or ""))
        elif event.event_type == TEXT_STREAM:
            transcript.add_paragraph(turn, str(payload.get("text") or ""))
        elif event.event_type == TOOL_CALL_COMPLETED:
            preview = str(payload.get("result_preview") or "")
            transcript.finish_tool(turn, str(payload.get("name") or "?"), preview)
        elif event.event_type == SESSION_CHAT_COMPLETED and payload.get("notice"):
            transcript.add_paragraph(turn, str(payload["notice"]))
    transcript.close(turn)
    return transcript.messages


def resume_thread_worker(host: ChatView, data: CockpitData, saved_id: str) -> None:
    """Load a saved conversation on a worker thread, and carry it on.

    The chat holds back new messages until this has finished. If the messages can't be
    loaded, the next one starts a session of its own, which still knows them.

    Args:
        host: The chat, whose ``_sending`` lock is taken.
        data: Reads the messages.
        saved_id: The id of the conversation in the session store.
    """
    try:
        events = data.history(saved_id)
        host.app.call_from_thread(host.carry_on, saved_id, events)
    except GatewayError as exc:
        warning = f"The earlier messages can't be shown: {exc}"
        host.app.call_from_thread(show_warning, host, warning)
    finally:
        host._sending.release()
