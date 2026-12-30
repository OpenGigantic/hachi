"""Past-session episodes: what a session did, saved when it ends and recalled in later turns.

An episode is a digest of the session's turns from the interaction log
(:func:`build_episode_summary`). The memory provider keeps it in
``journal/<session>.og`` and finds the episodes that match a turn's message, which
recall adds after the facts.
"""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING, Any

from hachi.core.memory._own_text import is_own_text, without_files
from hachi.core.memory._session import build_episode_summary

if TYPE_CHECKING:
    from hachi.core.memory._provider import MemoryProvider
    from hachi.core.sessions import SessionStore, Turn

logger = logging.getLogger(__name__)

# The newest turns an episode digests.
_TURNS_DIGESTED = 50
_NOT_KEPT = "[not kept]"
# How many of the newest sessions a start looks at for a missing episode.
_SESSIONS_CHECKED = 20


def save_session_episode(provider: MemoryProvider, store: SessionStore, session_id: str) -> str:
    """Save the episode of a session that is ending.

    It holds only what the user typed, and the answers that can't repeat a file, a web page,
    or another program's message (BB-1429).

    Args:
        provider: The session's memory provider.
        store: The session store that logged the session's turns.
        session_id: The session.

    Returns:
        The episode's id, ``BLOCKED:<threat>`` when the memory guard refused it, or an
        empty string when the session had no turns or the backend keeps no episodes.
    """
    newest_first = store.get_interactions(session_id=session_id, limit=_TURNS_DIGESTED)
    # A rewound turn stays in the log for the audit trail, but it isn't part of what the
    # session did, so the episode leaves it out.
    kept = [row for row in newest_first if not row.get("rewound_at")]
    turns = store.turns.read_newest(session_id, 2 * _TURNS_DIGESTED)
    summary = build_episode_summary(_keep_own_text(list(reversed(kept)), turns))
    if not summary:
        return ""
    episode_id = provider.save_episode(session_id, summary)
    logger.debug(
        "save_session_episode: session %s gave %r (%d chars)", session_id, episode_id, len(summary)
    )
    return episode_id


def save_missing_episodes(provider: MemoryProvider, store: SessionStore) -> None:
    """Save the episodes of recent sessions that a kill or a power cut ended (BB-646).

    A session that another process has open isn't one of them. Its episode is saved when it
    ends, so it never finds itself among the past sessions (BB-686).

    Args:
        provider: The memory provider of the session that starts.
        store: The session store that logged the sessions' turns.
    """
    for session in store.get_recent_sessions(limit=_SESSIONS_CHECKED):
        saved_id = session["id"]
        is_missing = session["ended_at"] is None and not provider.has_episode(saved_id)
        if is_missing and not store.links.is_open_elsewhere(saved_id):
            save_session_episode(provider, store, saved_id)


def _keep_own_text(rows: list[dict[str, Any]], turns: list[Turn]) -> list[dict[str, Any]]:
    """Return the log's rows without the text that came in from outside.

    The turns that the user took back or the model declined are left out.
    """
    own = {turn.text for turn in turns if is_own_text(turn)}
    outside = {turn.text for turn in turns} - own
    left_out = {
        turn.text
        for turn in turns
        if turn.role == "user" and (turn.is_forgotten or turn.is_declined)
    }
    kept = []
    for row in rows:
        message, answer = row["user_input"] or "", row["agent_output"] or ""
        if message in left_out:
            continue
        kept.append(
            {
                **row,
                "user_input": _NOT_KEPT if message in outside else without_files(message),
                # An answer whose message was never logged has no known origin.
                "agent_output": answer if not answer or answer in own else _NOT_KEPT,
            }
        )
    return kept


def add_episodes(
    results: list[dict[str, Any]],
    provider: MemoryProvider | None,
    query: str,
    top_k: int,
    own_session: str | None = None,
) -> list[dict[str, Any]]:
    """Return recall results followed by the matching episodes they don't already hold.

    Args:
        results: The facts recalled for the query.
        provider: The session's memory provider, if it has one.
        query: The text to search for.
        top_k: The most episodes to add; 0 adds none.
        own_session: The session that asks. A chat that was carried on has an episode too, and
            it only repeats what the model already has (BB-686).

    Returns:
        A new list; ``results`` alone when there are no episodes or the search fails.
    """
    if provider is None or top_k <= 0:
        return results
    try:
        episodes = provider.search_episodes(query, top_k)
    except Exception:
        # Boundary: a turn recalls its facts even when the episode search fails.
        logger.debug("add_episodes: episode search failed for query %r", query[:80], exc_info=True)
        return results
    left_out = {result.get("id") for result in results}
    left_out.add(f"journal/{own_session}:episode-{own_session}")
    return results + [episode for episode in episodes if episode.get("id") not in left_out]
