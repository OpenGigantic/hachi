"""The events of a saved conversation, in the form that a client gets while a turn runs."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from hachi.core.agent import read_ending
from hachi.gateway.turn_endings import ending_fields

if TYPE_CHECKING:
    from collections.abc import Iterable, Iterator, Mapping


def build_saved_events(messages: Iterable[Mapping[str, Any]]) -> list[dict[str, Any]]:
    """Return the events that show *messages*, numbered from 1.

    A question becomes ``session.turn.started``. An answer becomes a ``tool.call.completed``
    for each tool that it used, its text, and ``session.chat.completed``. The results of the
    tools aren't saved, so their events hold only the names.

    Args:
        messages: The messages, as ``SessionStore.get_session_messages`` returns them.
    """
    events: list[dict[str, Any]] = []
    for message in messages:
        for event_type, payload in _describe(message):
            events.append(
                {
                    "sequence": len(events) + 1,
                    "event_type": event_type,
                    "payload": payload,
                    "time": message.get("time") or message.get("timestamp") or "",
                    "turn_id": message.get("turn_id"),
                }
            )
    return events


def _describe(message: Mapping[str, Any]) -> Iterator[tuple[str, dict[str, Any]]]:
    """Return the type and the payload of each event of one message."""
    content = message.get("content") or ""
    match message.get("role"):
        case "user":
            yield "session.turn.started", {"user_text": content}
        case "tool":
            name = message.get("tool_name") or "tool"
            yield "tool.call.completed", {"name": name, "result_preview": content}
        case "assistant":
            for name in message.get("tools") or ():
                yield "tool.call.completed", {"name": name, "result_preview": ""}
            ending = read_ending(content)
            yield "text.stream.delta", {"text": ending.text}
            fields = {"model": message.get("model"), **ending_fields(ending)}
            yield "session.chat.completed", fields
