"""Give an agent the saved conversation it writes to: a new one, or one that it carries on."""

from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from hachi.core.sessions import ReopenedSession, SessionStore
    from hachi.gateway.orchestrator import AgentSession


def open_conversation(
    session: AgentSession, store: SessionStore, *, gateway_id: str | None, saved_id: str | None
) -> None:
    """Bind *session* to its row in the session store, before it serves its first turn.

    An agent that carries on its own gateway session's conversation writes to the same row,
    so its cost, its title, and its owner stay (BB-353). Every other agent gets a new row.

    Args:
        session: The agent's session, which has not run a turn yet.
        store: The session store.
        gateway_id: The gateway session, or None outside the gateway.
        saved_id: The conversation whose history the agent starts from, if any.
    """
    reopened = None
    if gateway_id is not None and saved_id is not None:
        reopened = store.links.reopen(saved_id, gateway_id, session.model_name)
    if reopened is not None and saved_id is not None:
        session._session_store = store
        session._session_id = saved_id
        _carry_on(session, reopened)
        run = reopened.run
    else:
        session.set_session_store(store, model=session.model_name)
        if gateway_id is None or session._session_id is None:
            return
        run = store.links.link(session._session_id, gateway_id)
    session._read_models.start_run(run)


def _carry_on(session: AgentSession, reopened: ReopenedSession) -> None:
    """Start where the conversation stands, so its spending caps still count what it cost."""
    session.surface = reopened.surface
    session._title_generated = reopened.has_title
    session.loop.cost_tracker.carry_over(
        reopened.total_tokens - session._last_recorded_tokens,
        reopened.total_cost_usd - session._last_recorded_cost_usd,
    )
    # The daily ledger holds this cost already, so only what comes on top is added to it.
    session._last_recorded_cost_usd = reopened.total_cost_usd
    session._last_recorded_tokens = reopened.total_tokens


def read_again_before_first_turn(session: AgentSession, *, gateway_id: str, saved_id: str) -> None:
    """Make an agent that replaces a running one load the conversation when it is first used.

    The agent before it can still be in a turn. That turn is saved after this agent has
    started, and before its own first turn, so what it loaded at the start can be too old.

    Args:
        session: The new agent's session, which has not run a turn yet.
        gateway_id: The gateway session.
        saved_id: The conversation.
    """

    def _read_again() -> None:
        store = session._session_store
        reopened = store and store.links.reopen(saved_id, gateway_id, session.model_name)
        if reopened:
            _carry_on(session, reopened)
            session.memory.reset()
            session.resume_from_session(saved_id)
        session.before_first_turn = None

    session.before_first_turn = _read_again
