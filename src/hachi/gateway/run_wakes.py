"""Save a suspended task, and queue the jobs that carry it on."""

from __future__ import annotations

import logging
import uuid
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any

from hachi.core.events import RUN_SUSPENDED, now_iso
from hachi.core.runtime import store, waits
from hachi.core.runtime.state import RunState, RunStatus, WaitCondition, WaitKind
from hachi.gateway._waiting_runs import run_so_far
from hachi.jobs import Job

if TYPE_CHECKING:
    from hachi.core.agent import SuspendWorkflow
    from hachi.gateway.orchestrator import AgentSession
    from hachi.jobs import JobQueue

logger = logging.getLogger(__name__)

_WAKE = "resume_run"


def save_wait(session: AgentSession, turn_id: str, wait: SuspendWorkflow) -> str:
    """Save the task that a turn suspended, so that a wake or its time can carry it on.

    Args:
        session: The session whose turn has just ended.
        turn_id: The turn.
        wait: What the task waits for.

    Returns:
        What to add to the turn's reply if the task won't go on as promised, or nothing.
    """
    run = _build_run(session, turn_id, wait)
    try:
        store.RunStateStore().upsert(run)
    except Exception as exc:  # A boundary: the turn has ended, and its reply says what failed.
        logger.warning("Could not save the task that turn %s suspended", turn_id, exc_info=True)
        return (
            f"\n\n[Hachi couldn't save this task: {exc}. "
            "It won't go on by itself, so ask again later.]"
        )
    _announce(session, turn_id, run)
    try:
        if run.wait and run.wait.kind is WaitKind.TIME and session._job_queue is not None:
            session._job_queue.enqueue(timed_wake_job(run, run.wait.key))
    except Exception as exc:  # A boundary, as above. ``queue_missing_wakes`` repairs it.
        logger.warning("Could not queue the wake of run %s", run.run_id, exc_info=True)
        return (
            f"\n\n[Hachi couldn't plan this task for its time: {exc}. It goes on only after "
            "the next start of Hachi, so ask again if that is too late.]"
        )
    return ""


def _build_run(session: AgentSession, turn_id: str, wait: SuspendWorkflow) -> RunState:
    """Return the saved form of a task that waits. An unknown wait is one for a person."""
    now, scheduled = now_iso(), run_so_far(session)
    kind = WaitKind(wait.wait_kind) if wait.wait_kind in set(WaitKind) else WaitKind.USER
    payload: dict[str, Any] = {"reason": wait.reason, "turn_id": turn_id}
    if scheduled:
        payload["scheduled"] = scheduled.model_dump(mode="json")
    return RunState(
        run_id=str(uuid.uuid4()),
        session_id=session._session_id or "",
        status=RunStatus.WAITING,
        wait=WaitCondition(kind=kind, key=wait.wait_key, created_at=now),
        payload=payload,
        updated_at=now,
    )


def _announce(session: AgentSession, turn_id: str, run: RunState) -> None:
    """Tell this process that a task waits. The task is saved, whether or not that works."""
    if run.wait is None:
        return
    event = {
        "run_id": run.run_id,
        "session_id": run.session_id,
        "turn_id": turn_id,
        "wait_kind": run.wait.kind.value,
        "wait_key": run.wait.key,
        "reason": run.payload["reason"],
    }
    try:
        waits.get_wait_registry().arm(run.run_id, run.wait)
        session._emit_event(RUN_SUSPENDED, event)
    except Exception:  # A boundary: a listener that fails must not take the reply away.
        logger.warning("Could not announce that run %s waits", run.run_id, exc_info=True)


def wake_job(run: RunState, result: dict[str, Any]) -> Job:
    """Return the job that carries on *run* now.

    Args:
        run: The run as the person who wakes it saw it.
        result: What it waited for.
    """
    # Only a wake for this attempt may repeat a task that was cut off.
    retry = {"retry_of": run.updated_at} if run.detail else {}
    return Job(
        job_id="",
        name=f"wake:{run.run_id[:8]}",
        handler_name=_WAKE,
        payload={"run_id": run.run_id, "result": result, **retry},
        session_id=run.session_id,
    )


def timed_wake_job(run: RunState, time: str) -> Job:
    """Return the job that carries on *run* at a time, if nothing did it before.

    Args:
        run: The run, which waits for the time.
        time: The time in ISO 8601, with its offset.
    """
    job = wake_job(run, {"time": time})
    job.scheduled_for = datetime.fromisoformat(time).astimezone(UTC).isoformat()
    return job


def queue_missing_wakes(queue: JobQueue) -> None:
    """Queue the wake of each task that waits for a time and has no job for it (BB-760).

    A task that was cut off isn't one of them, because nothing repeats it unasked. Neither is
    one that 0.4.0 saved. That version never woke a task, so nobody expects it any more.

    Args:
        queue: The queue whose worker carries on tasks.
    """
    runs = store.RunStateStore()
    try:
        waiting = [run for run in runs.waiting() if run.turn_id and not run.detail]
    finally:
        runs.close()
    queued = {job.payload.get("run_id") for job in queue.find_unfinished(_WAKE)}
    for run in waiting:
        if run.wait and run.wait.kind is WaitKind.TIME and run.run_id not in queued:
            queue.enqueue(timed_wake_job(run, run.wait.key))
