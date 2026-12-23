"""Search in past conversations for the agent, by words, by date, or both."""

from __future__ import annotations

import datetime
from typing import TYPE_CHECKING

from hachi.core.memory import is_own_text
from hachi.core.security import guard_untrusted
from hachi.core.sessions import ATTACHED_FILE, Period
from hachi.core.storage import find_excerpt

if TYPE_CHECKING:
    from collections.abc import Iterable

    from hachi.core.sessions import SessionStore, Turn, TurnStore

_MAX_RESULTS = 50
_MATCHES_SHOWN = 10
_MATCH_CHARS = 400
# A list of a period shows more messages, and less of each.
_LISTED = 40
_LISTED_CHARS = 200


def search_past_sessions(
    store: SessionStore, query: str = "", since: str = "", until: str = "", limit: int = 0
) -> str:
    """Find what was said in past conversations, and write it for the model.

    Args:
        store: Where every session's messages are.
        query: The words to look for. Without any, the period's messages are listed.
        since: The first day, as ``YYYY-MM-DD`` in the user's time zone.
        until: The last day, which is included.
        limit: The most messages to show, or 0 for the usual number.

    Returns:
        The messages with their dates, or what to change about the search. Those that can
        hold text from outside come last, labeled as data.
    """
    if not (query.strip() or since or until):
        return "Give a query, a first day (since), a last day (until), or both words and days."
    try:
        period = _read_period(since, until)
    except ValueError:
        return "Write since and until as a date such as 2026-10-31."
    turns = store.turns
    limit = min(max(limit, 0), _MAX_RESULTS)
    found = _find_words(turns, query, limit or _MATCHES_SHOWN, period)
    if found:
        return _write(f"{len(found)} messages match.", found, query, _MATCH_CHARS)
    if not (since or until):
        return f"No past conversation mentions {query!r}. Try other words, or since and until."
    listed, total = turns.read_period(period, limit or _LISTED)
    if not listed:
        return "No past conversation is from that time."
    heading = f"{len(listed)} of the {total} messages that were sent to you in that time."
    if len(listed) < total:
        heading += f" For the rest, give fewer days or a higher limit (at most {_MAX_RESULTS})."
    if query.strip():
        heading = f"Nothing from that time mentions {query!r}. {heading}"
    return _write(heading, listed, query, _LISTED_CHARS)


def _find_words(turns: TurnStore, query: str, limit: int, period: Period) -> list[Turn]:
    text = query.strip()
    if not text:
        return []
    return turns.search(text, limit, period) or turns.find_text(text, limit, period)


def _read_period(since: str, until: str) -> Period:
    """Turn two days of the user's calendar into moments.

    Raises:
        ValueError: If one isn't a date.
    """
    first = datetime.date.fromisoformat(since.strip()) if since else None
    last = datetime.date.fromisoformat(until.strip()) if until else None
    return Period(
        None if first is None else _midnight(first),
        None if last is None else _midnight(last + datetime.timedelta(days=1)),
    )


def _midnight(day: datetime.date) -> datetime.datetime:
    return datetime.datetime.combine(day, datetime.time.min).astimezone()


def _speaker(turn: Turn) -> str:
    if turn.role == "assistant":
        return "You answered"
    return "User" if turn.from_user else "Not typed by the user"


def _write(heading: str, turns: Iterable[Turn], query: str, size: int) -> str:
    own: list[str] = []
    outside: list[str] = []
    for turn in turns:
        is_own = is_own_text(turn) and ATTACHED_FILE not in turn.text
        day = f"{turn.said_at.astimezone():%Y-%m-%d}"
        text = " ".join(find_excerpt(turn.text, query, size).split())
        lines = own if is_own else outside
        lines.append(f"- {day} {_speaker(turn)} (session {turn.session_id}): {text}")
    parts = [heading, *own]
    if outside:
        labeled, _ = guard_untrusted(
            "\n".join(outside),
            "past messages that can repeat a file, a web page, or another person",
        )
        parts.append(labeled)
    return "\n".join(parts)
