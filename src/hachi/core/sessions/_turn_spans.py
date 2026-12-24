"""When a turn of a conversation ran, to find what other stores noted during it."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

# A background job writes some records, so the last ones of a turn can come after its end.
_LATE = timedelta(seconds=2)


@dataclass(frozen=True, slots=True)
class TurnSpan:
    """A turn, by its id and by its time.

    Records of older versions don't name their turn. Only their time tells that they are from
    this one. The times are in UTC and in ISO 8601, so SQL can compare them as text.

    Attributes:
        session_id: The conversation.
        turn_id: The turn's id, or an empty string if unknown.
        after: Each record of the turn is younger than this. It is empty for the first turn.
        until: No record of the turn is younger than this.
    """

    session_id: str
    turn_id: str
    after: str
    until: str


def build_span(
    session_id: str, turn_id: str, previous_end: datetime | None, end: datetime
) -> TurnSpan:
    """Return the span of a turn.

    Args:
        session_id: The conversation.
        turn_id: The turn's id, or an empty string if unknown.
        previous_end: When the turn before it was logged, or None for the first one.
        end: When the turn was logged, which happens at its end.
    """
    after = _write_time(previous_end + _LATE) if previous_end else ""
    return TurnSpan(session_id, turn_id, after, _write_time(end + _LATE))


def _write_time(moment: datetime) -> str:
    return moment.astimezone(UTC).isoformat()
