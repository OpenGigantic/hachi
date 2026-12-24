"""The jobs that carry on a suspended task."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any

from hachi.gateway._waiting_runs import run_so_far
from hachi.jobs import Job

if TYPE_CHECKING:
    from hachi.core.runtime.state import RunState
    from hachi.gateway.orchestrator import AgentSession


def wait_payload(session: AgentSession, reason: str) -> dict[str, Any]:
    """Return what to keep with a task that waits.

    Args:
        session: The session whose turn has just ended.
        reason: Why the task waits.
    """
    run = run_so_far(session)
    return {"reason": reason} | ({"scheduled": run.model_dump(mode="json")} if run else {})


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
        handler_name="resume_run",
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
