"""Finds the saved conversation that a one-shot run goes on with, and keeps it for the run."""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import ExitStack, contextmanager

from hachi.cli.run_status import RunStatus
from hachi.core.errors import HachiError
from hachi.core.sessions import SavedSession, SessionStore


class ConversationUnavailableError(HachiError):
    """A one-shot run can't go on with the chosen conversation, and exits with ``status``."""

    def __init__(self, reason: str, status: RunStatus) -> None:
        super().__init__(reason, code="cli.conversation_unavailable")
        self.status = status


@contextmanager
def keep_conversation(session_id: str) -> Iterator[SavedSession]:
    """Yield the conversation with an id, which no other process has open at the start.

    No other one-shot run can go on with it until the block ends. A gateway doesn't check
    this for a message from a client, and a schedule doesn't for its next run.

    Raises:
        ConversationUnavailableError: If there is no such conversation, if it is closed, or
            if another Hachi has it open.
    """
    store = SessionStore()
    with ExitStack() as kept:
        kept.callback(store.shutdown)
        saved = _find(store, session_id)
        try:
            kept.enter_context(store.links.hold_alone(saved.saved_id))
        except BlockingIOError as exc:
            raise ConversationUnavailableError(
                f"The conversation {session_id} is open in another Hachi. Stop that "
                "Hachi, then run the task again.",
                RunStatus.FAILED,
            ) from exc
        yield _find(store, session_id)  # It can have been closed until the hold began.


def _find(store: SessionStore, session_id: str) -> SavedSession:
    saved = store.links.find(session_id)
    if saved is None:
        reason = f"There is no conversation {session_id}. Run hachi session list to see the ids."
    elif saved.is_closed:
        reason = f"The conversation {session_id} is closed, so nothing can be added to it."
    else:
        return saved
    raise ConversationUnavailableError(reason, RunStatus.WRONG_USAGE)
