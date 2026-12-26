"""What a scheduled run takes along from one agent to the next, because it waits in between."""

from __future__ import annotations

import logging
import sqlite3
from typing import TYPE_CHECKING

from hachi.core.errors import HachiError
from hachi.core.runtime.store import RunStateStore
from hachi.gateway._session_conversation import count_earlier_spend

if TYPE_CHECKING:
    from hachi.core.runtime.state import ScheduledRun
    from hachi.gateway.orchestrator import AgentSession

logger = logging.getLogger(__name__)


def note_turn(session: AgentSession, turn_id: str) -> None:
    """Note a turn that has just ended, if *session* does a scheduled run.

    Args:
        session: The session.
        turn_id: The turn.
    """
    if session.scheduled_run is not None:
        turns = (*session.scheduled_run.turns, turn_id)
        session.scheduled_run = session.scheduled_run.model_copy(update={"turns": turns})


def run_so_far(session: AgentSession) -> ScheduledRun | None:
    """Return the scheduled run that *session* does, with what it has used until now."""
    if session.scheduled_run is None:
        return None
    tracker = session.loop.cost_tracker
    spent = tracker.snapshot()
    used = {
        "request_tokens": tracker.spend_scope.fresh_since_request(spent),
        "total_tokens": spent.total_tokens,
        "cost_usd": spent.estimated_cost_usd,
    }
    return session.scheduled_run.model_copy(update=used)


def restore_run(agent: AgentSession, run: ScheduledRun) -> None:
    """Give the agent of a run that waited what was said and spent in this run so far.

    Args:
        agent: The agent from ``boot_for_run``, which has not run a turn yet.
        run: The run.

    Raises:
        HachiError: If the messages aren't saved any more. Without them, the model wouldn't
            know the task.
    """
    # At least the task and why it waits. A later attempt can have ended without an answer.
    if agent.resume_from_session(agent._session_id or "", turns=run.turns) < 2:
        raise HachiError("What was said in this run is no longer saved, so it can't go on.")
    agent.scheduled_run = run
    tracker = agent.loop.cost_tracker
    scope, counted = tracker.spend_scope, tracker.snapshot()
    count_earlier_spend(agent, run.total_tokens, run.cost_usd)
    # The caps count the run (BB-727), and not what the conversation cost besides it.
    scope.earlier_tokens += counted.total_tokens - run.total_tokens
    scope.earlier_usd += counted.estimated_cost_usd - run.cost_usd
    scope.carry_over_request(tracker.snapshot(), run.request_tokens)


def save_run_so_far(agent: AgentSession) -> None:
    """Save what a woken run did, because it waits again if something cut it off (BB-728)."""
    run = run_so_far(agent)
    if run is None or not run.task_id:
        return
    try:
        store = RunStateStore()
        try:
            store.save_scheduled(run.task_id, run)
        finally:
            store.close()
    except sqlite3.Error:
        logger.warning("Could not save how far a scheduled run came", exc_info=True)
