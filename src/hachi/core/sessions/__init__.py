"""Session persistence and titles.

Code outside this package imports only the names below. The modules inside are
private: ``_store`` keeps each session's messages, tool calls, costs, and metadata
in SQLite, ``_session_links`` keeps which gateway session a saved one belongs to,
``_turn_search`` finds messages by their words, ``_turn_pieces`` does so for text without
spaces, ``_repeats`` finds those that say the same as a fact, ``_forgotten`` keeps which of
them the user took back, ``_turn_spans`` says when a turn ran, and ``_titler`` names a
session from its first exchange.
"""

from typing import TYPE_CHECKING

from hachi.core._lazy_exports import lazy_exports

if TYPE_CHECKING:
    from hachi.core.sessions._forgotten import ERASED
    from hachi.core.sessions._fork import ForkedSession, SessionForkError, fork_session
    from hachi.core.sessions._session_links import ReopenedSession, SavedSession
    from hachi.core.sessions._store import SessionStore
    from hachi.core.sessions._titler import fallback_title, generate_title
    from hachi.core.sessions._turn_search import (
        ATTACHED_FILE,
        RESUMED_TASK,
        Period,
        Turn,
        TurnStore,
    )
    from hachi.core.sessions._turn_spans import TurnSpan

_EXPORTS = {
    "ATTACHED_FILE": "_turn_search",
    "ERASED": "_forgotten",
    "ForkedSession": "_fork",
    "RESUMED_TASK": "_turn_search",
    "Period": "_turn_search",
    "ReopenedSession": "_session_links",
    "SavedSession": "_session_links",
    "SessionForkError": "_fork",
    "SessionStore": "_store",
    "Turn": "_turn_search",
    "TurnSpan": "_turn_spans",
    "TurnStore": "_turn_search",
    "fallback_title": "_titler",
    "fork_session": "_fork",
    "generate_title": "_titler",
}

__all__ = [
    "ATTACHED_FILE",
    "ERASED",
    "RESUMED_TASK",
    "ForkedSession",
    "Period",
    "ReopenedSession",
    "SavedSession",
    "SessionForkError",
    "SessionStore",
    "Turn",
    "TurnSpan",
    "TurnStore",
    "fallback_title",
    "fork_session",
    "generate_title",
]

if not TYPE_CHECKING:
    __getattr__, __dir__ = lazy_exports(__name__, globals(), _EXPORTS)
