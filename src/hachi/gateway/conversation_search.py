"""Finds saved conversations by what was said in them."""

from __future__ import annotations

from typing import TYPE_CHECKING

from hachi.core.security import redact_secrets
from hachi.core.sessions import Period
from hachi.core.storage import find_excerpt
from hachi.gateway.schemas.sessions import ConversationMatch

if TYPE_CHECKING:
    from hachi.core.sessions import SessionStore, Turn
    from hachi.gateway.session_view import SessionFilter

_MESSAGES_READ = 200
_EXCERPT_CHARS = 100


def find_conversations(
    store: SessionStore, query: str, limit: int, may_see: SessionFilter
) -> list[ConversationMatch]:
    """Return the conversations that mention *query*, each with one message that does.

    A person sees the matches while typing, so the text is first looked up as it is, also
    inside a word. If nothing holds it, the messages that share words with it are found.

    Args:
        store: The saved conversations.
        query: The text to look for.
        limit: The most conversations to return.
        may_see: Whether the caller may see a conversation.
    """
    text = query.strip()
    if not text:
        return []
    found = store.turns.find_text(text, _MESSAGES_READ, Period())
    best: dict[str, Turn] = {}
    for turn in found or store.turns.search(text, _MESSAGES_READ):
        best.setdefault(turn.session_id, turn)
    visible = [turn for session_id, turn in best.items() if may_see(session_id)]
    return [_describe(store, turn, text) for turn in visible[:limit]]


def _describe(store: SessionStore, turn: Turn, query: str) -> ConversationMatch:
    clean, _ = redact_secrets(turn.text)
    session = store.get_session(turn.session_id) or {}
    return ConversationMatch(
        session_id=turn.session_id,
        title=session.get("title"),
        excerpt=" ".join(find_excerpt(clean, query, _EXCERPT_CHARS).split()),
        said_at=turn.said_at,
    )
