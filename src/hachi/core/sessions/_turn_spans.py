"""When a turn of a conversation ran, to find what other stores noted during it."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

# A background job writes some records, so the last ones of a turn can come after its end.
_LATE = timedelta(seconds=2)
# How long before the end of a turn a record can be from it if nothing else tells. The turns
# before this one can be deleted, so their end alone would take in too much.
_LONGEST_TURN = timedelta(hours=1)


@dataclass(frozen=True, slots=True)
class TurnSpan:
    """A turn, by its id and by its time.

    Records of older versions don't name their turn. Only their time tells that they are from
    this one. The times are in UTC and in ISO 8601, so SQL can compare them as text.

    Attributes:
        session_id: The conversation.
        turn_id: The turn's id, or an empty string if unknown.
        after: Each record of the turn is younger than this. It is empty for the first turn.
        after_any: The same for a record that doesn't name its conversation. It counts as one
            of the next turn that ended in any conversation, if that was within an hour.
        until: No record of the turn is younger than this.
    """

    session_id: str
    turn_id: str
    after: str
    after_any: str
    until: str


def build_span(
    session_id: str,
    turn_id: str,
    previous_ends: tuple[datetime | None, datetime | None],
    end: datetime,
) -> TurnSpan:
    """Return the span of a turn.

    Args:
        session_id: The conversation.
        turn_id: The turn's id, or an empty string if unknown.
        previous_ends: When the turn before it was logged, in its conversation and in any. Each
            one is None if there was none.
        end: When the turn was logged, which happens at its end.
    """
    previous, previous_any = previous_ends
    earliest = end - _LONGEST_TURN
    return TurnSpan(
        session_id,
        turn_id,
        after=_write_time(previous + _LATE) if previous else "",
        after_any=_write_time(max(previous_any + _LATE, earliest) if previous_any else earliest),
        until=_write_time(end + _LATE),
    )


def _write_time(moment: datetime) -> str:
    return moment.astimezone(UTC).isoformat()
