"""Give an agent the saved conversation it writes to: a new one, or one that it carries on."""

from __future__ import annotations

from typing import TYPE_CHECKING

from hachi.core.sessions import SavedSession
from hachi.gateway.schedule_runs import SCHEDULE_SURFACE

if TYPE_CHECKING:
    from hachi.core.sessions import ReopenedSession, SessionStore
    from hachi.gateway.orchestrator import AgentSession


def read_ids(
    session_id: str | None, resumed: str | SavedSession | None
) -> tuple[str | None, str | None]:
    """Return the gateway id to open a conversation for, and the saved id to start from.

    A saved conversation is opened for its own gateway id, so the agent carries it on.
    """
    if isinstance(resumed, SavedSession):
        return resumed.gateway_id, resumed.saved_id
    return session_id, resumed


def open_conversation(
    session: AgentSession, store: SessionStore, *, gateway_id: str | None, saved_id: str | None
) -> None:
    """Bind *session* to its row in the session store, before it serves its first turn.

    An agent that carries on its own gateway session's conversation writes to the same row,
    so its cost, its title, and its owner stay (BB-1439). Every other agent gets a new row.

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
        if session._session_id is None:
            return
        run = 0 if gateway_id is None else store.links.link(session._session_id, gateway_id)
    if run:
        session._read_models.start_run(run)
    session._run = run
    session._release_conversation = store.links.hold(session._session_id, run)


def _carry_on(session: AgentSession, reopened: ReopenedSession) -> None:
    """Start where the conversation stands, so its spending caps still count what it cost.

    Each run of a schedule has the caps to itself. The runs share a conversation, so its
    total would otherwise use them up for good.
    """
    session.surface = reopened.surface
    session._title_generated = reopened.has_title
    tracker = session.loop.cost_tracker
    if reopened.surface == SCHEDULE_SURFACE:
        tracker.spend_scope.earlier_tokens = reopened.total_tokens
        tracker.spend_scope.earlier_usd = reopened.total_cost_usd
    else:
        count_earlier_spend(session, reopened.total_tokens, reopened.total_cost_usd)
    # A task that goes on by itself doesn't get a new allowance with each agent (BB-711).
    tracker.spend_scope.carry_over_request(tracker.snapshot(), reopened.request_tokens)


def count_earlier_spend(session: AgentSession, total_tokens: int, total_usd: float) -> None:
    """Let the caps of *session* count what other agents spent before it.

    Args:
        session: The agent's session, which has not run a turn yet.
        total_tokens: All the tokens that the caps should count from now on.
        total_usd: What they cost.
    """
    session.loop.cost_tracker.carry_over(
        total_tokens - session._last_recorded_tokens, total_usd - session._last_recorded_cost_usd
    )
    # The daily ledger holds this cost already, so only what comes on top is added to it.
    session._last_recorded_cost_usd = total_usd
    session._last_recorded_tokens = total_tokens


def count_other_turns(session: AgentSession) -> None:
    """Count what another agent spent on the conversation after *session* opened it.

    Args:
        session: The agent's session, which has not run a turn yet.
    """
    if session._session_store is None or session._session_id is None:
        return
    saved = session._session_store.links.read(session._session_id)
    if saved is not None:
        _carry_on(session, saved)
