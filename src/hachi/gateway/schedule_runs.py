"""One run of a schedule: its own agent, its conversation, and how it ended."""

from __future__ import annotations

import logging
import re
import uuid
from typing import TYPE_CHECKING, Any

from hachi.core.agent import TurnOutcome, read_ending
from hachi.core.errors import HachiError
from hachi.core.events import JOB_COMPLETED, JOB_FAILED, JOB_STARTED, now_iso
from hachi.core.runtime.state import ScheduledRun
from hachi.core.security import UNTRUSTED_MARK, redact_secrets
from hachi.core.sessions import SessionStore
from hachi.jobs.scheduler import RunNotStartedError, RunOutcome, RunResult, deliver_result

if TYPE_CHECKING:
    from collections.abc import Callable

    from hachi.gateway.orchestrator import AgentSession
    from hachi.jobs.scheduler import Schedule

    Emit = Callable[[str, dict[str, Any]], None]

logger = logging.getLogger(__name__)

SCHEDULE_SURFACE = "schedule"

_OUTCOMES = {
    TurnOutcome.FINISHED: RunOutcome.COMPLETED,
    TurnOutcome.EMPTY: RunOutcome.FAILED,
    TurnOutcome.DECLINED: RunOutcome.FAILED,
    TurnOutcome.SPENDING_LIMIT: RunOutcome.LIMIT,
    TurnOutcome.STEP_LIMIT: RunOutcome.LIMIT,
    TurnOutcome.TIME_LIMIT: RunOutcome.LIMIT,
    TurnOutcome.CANCELLED: RunOutcome.INTERRUPTED,
    TurnOutcome.SUSPENDED: RunOutcome.WAITING,
    TurnOutcome.CUT_OFF: RunOutcome.FAILED,
    TurnOutcome.WINDOW_FULL: RunOutcome.FAILED,
    TurnOutcome.BROKEN_OFF: RunOutcome.FAILED,
}
_NOT_FAILED = frozenset({RunOutcome.COMPLETED, RunOutcome.WAITING})

# How the result of a tool starts when Hachi or a person refused the call. A tool that can
# quote a message is labeled as untrusted, and then only the mark of such a tool counts.
_REFUSAL = re.compile(
    r"(?:⛔ )?(?:Permission Denied|Action not approved): (?P<reason>.+)"
    rf"|[^\n]*\n{re.escape(UNTRUSTED_MARK)}[^\n]*\n⛔ Action not approved: (?P<quoted>.+)"
)
_ALL_TOOL_CALLS = 500  # As many as an agent keeps.


def conversation_of(schedule_id: str) -> str:
    """Return the gateway id of the conversation that the runs of a schedule are saved in."""
    return f"schedule-{schedule_id}"


def boot_for_run(
    schedule: Schedule,
    boot: Callable[..., AgentSession],
    on_event: Callable[[str, dict[str, Any]], None] | None = None,
) -> AgentSession:
    """Start an agent for one run. Its caller shuts it down.

    Every run of a schedule is saved in one conversation, which is named after the schedule.
    The agent doesn't read what is in it, so each run starts with an empty context.

    Args:
        schedule: The schedule.
        boot: ``boot_agent``, or what stands in for it.
        on_event: Receives the agent's events.
    """
    gateway_id = conversation_of(schedule.schedule_id)
    saved_id = _find_conversation(gateway_id)
    agent = boot(on_event=on_event, session_id=gateway_id, resume_session_id=saved_id)
    agent.memory.reset()
    agent.surface = SCHEDULE_SURFACE
    agent.scheduled_run = ScheduledRun(schedule_id=schedule.schedule_id)
    agent._title_generated = True
    store = agent._session_store
    if saved_id is None and store is not None and agent._session_id is not None:
        store.links.save_surface(gateway_id, SCHEDULE_SURFACE)
        store.set_session_title(agent._session_id, schedule.name)
    return agent


def restore_run(agent: AgentSession, run: ScheduledRun) -> None:
    """Give the agent of a run that waited what was said in this run so far.

    Args:
        agent: The agent from :func:`boot_for_run`.
        run: The run.

    Raises:
        HachiError: If the messages aren't saved any more. Without them, the model wouldn't
            know the task.
    """
    saved_id = agent._session_id or ""
    if agent.resume_from_session(saved_id, turns=run.turns) < 2 * len(run.turns):
        raise HachiError("What was said in this run is no longer saved, so it can't go on.")
    agent.scheduled_run = run
    tracker = agent.loop.cost_tracker
    tracker.spend_scope.carry_over_request(tracker.snapshot(), run.request_tokens)


def _find_conversation(gateway_id: str) -> str | None:
    store = SessionStore()
    try:
        saved = store.links.find(gateway_id)
    finally:
        store.shutdown()
    return None if saved is None or saved.is_closed else saved.saved_id


def send_task(agent: AgentSession, schedule: Schedule) -> RunResult:
    """Send the schedule's task to *agent*, deliver the reply, and return how it went.

    A turn that raised has failed, and its result still names the conversation and the cost.
    """
    started_at, spent_before = now_iso(), _cost(agent)
    try:
        reply = agent.chat(schedule.task, surface=SCHEDULE_SURFACE)
    except Exception as exc:  # A boundary: the turn can fail in any way.
        return _failure(schedule, exc, agent._session_id, _cost(agent) - spent_before)
    deliver_result(schedule, reply)
    return read_result(agent, reply, started_at=started_at, spent_before=spent_before)


def read_result(
    agent: AgentSession, reply: str, *, started_at: str = "", spent_before: float = 0.0
) -> RunResult:
    """Return how a run ended.

    Args:
        agent: The agent that did the run.
        reply: What its turn returned.
        started_at: When the turn started, if the agent had other turns before.
        spent_before: What the agent had cost before the turn.
    """
    ending = read_ending(reply)
    outcome, detail = _OUTCOMES[ending.outcome], ending.cause
    if outcome is RunOutcome.COMPLETED and (refusals := _refusals(agent, started_at)):
        outcome, detail = RunOutcome.REFUSED, " ".join(refusals)
    return RunResult(outcome, detail, agent._session_id, _cost(agent) - spent_before)


def _failure(
    schedule: Schedule, error: Exception, session_id: str | None = None, cost: float | None = None
) -> RunResult:
    """Log what a run raised, from the ``except`` block that caught it, and return its result."""
    logger.exception("Schedule fire error for '%s'", schedule.name)
    reason = redact_secrets(str(error) or type(error).__name__)[0]
    return RunResult(RunOutcome.FAILED, reason, session_id, cost)


def _cost(agent: AgentSession) -> float:
    spent: float = agent.loop.cost_tracker.snapshot().estimated_cost_usd
    return spent


def _refusals(agent: AgentSession, started_at: str) -> list[str]:
    """Return why Hachi refused tool calls since *started_at*, each reason once."""
    calls = agent.snapshot_tool_calls(limit=_ALL_TOOL_CALLS)
    found = [
        f"{call.name}: {(match['reason'] or match['quoted']).strip()}"
        for call in calls
        if call.timestamp >= started_at and (match := _REFUSAL.match(call.detail))
    ]
    return list(dict.fromkeys(found))


def announced_run(schedule: Schedule, emit: Emit, run: Callable[[], RunResult]) -> RunResult:
    """Do a run, and tell the lists of active and failed jobs about it.

    Args:
        schedule: The schedule.
        emit: Receives the ``job.*`` events.
        run: Does the run.

    Returns:
        How the run ended. A run that raised has failed.

    Raises:
        RunNotStartedError: If the run ended before its task began.
    """
    job = {
        "job_id": f"schedule:{schedule.schedule_id}:{uuid.uuid4().hex[:8]}",
        "job_name": schedule.name,
        "kind": "schedule",
        "label": schedule.name,
    }
    emit(JOB_STARTED, job)
    try:
        result = run()
    except RunNotStartedError:
        raise
    except Exception as exc:  # A boundary: one failed run must not stop the other schedules.
        result = _failure(schedule, exc)
    if result.outcome in _NOT_FAILED:
        emit(JOB_COMPLETED, job)
        return result
    logger.warning("Schedule '%s' ended as %s: %s", schedule.name, result.outcome, result.detail)
    failure = {"status": "failed", "outcome": result.outcome.value, "error": result.detail}
    emit(JOB_FAILED, {**job, **failure})
    return result


def run_in_chat(session: AgentSession, emit: Emit, schedule: Schedule) -> RunResult:
    """Do a run in an open chat, which is what "Run now" in that chat's gateway does.

    Args:
        session: The chat's agent.
        emit: Receives the ``job.*`` events.
        schedule: The schedule.
    """
    return announced_run(schedule, emit, lambda: send_task(session, schedule))
