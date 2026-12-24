"""The jobs that carry on a suspended task."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any

from hachi.core.runtime.state import WaitKind
from hachi.core.runtime.store import RunStateStore
from hachi.gateway._waiting_runs import run_so_far
from hachi.jobs import Job

if TYPE_CHECKING:
    from hachi.core.runtime.state import RunState
    from hachi.gateway.orchestrator import AgentSession
    from hachi.jobs import JobQueue

_WAKE = "resume_run"


def wait_payload(session: AgentSession, turn_id: str, reason: str) -> dict[str, Any]:
    """Return what to keep with a task that waits.

    Args:
        session: The session whose turn has just ended.
        turn_id: The turn.
        reason: Why the task waits.
    """
    run = run_so_far(session)
    scheduled = {"scheduled": run.model_dump(mode="json")} if run else {}
    return {"reason": reason, "turn_id": turn_id, **scheduled}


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
    store = RunStateStore()
    try:
        waiting = [run for run in store.waiting() if run.turn_id and not run.detail]
    finally:
        store.close()
    queued = {job.payload.get("run_id") for job in queue.find_unfinished(_WAKE)}
    for run in waiting:
        if run.wait and run.wait.kind is WaitKind.TIME and run.run_id not in queued:
            queue.enqueue(timed_wake_job(run, run.wait.key))
