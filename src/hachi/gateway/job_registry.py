"""The handlers of the jobs that Hachi saves in its queue."""

from __future__ import annotations

from functools import partial
from typing import TYPE_CHECKING

from hachi.core.runtime import job_handlers
from hachi.core.runtime.resume import can_resume
from hachi.jobs import JobRegistry

if TYPE_CHECKING:
    from hachi.core.events import EventBus
    from hachi.jobs import Job


def build_job_registry(event_bus: EventBus | None = None) -> JobRegistry:
    """Return a registry that can do every saved job.

    All workers share one queue, and a worker fails a job for good when it has no handler
    for it. So each worker needs all of them, also one that is started for a single kind.

    Args:
        event_bus: Where a file's extraction is announced (BB-158), if anyone listens.
    """
    registry = JobRegistry()
    registry.register("extract_fact", job_handlers.retry_extract_fact)
    registry.register("generate_title", job_handlers.handle_generate_title)
    registry.register("resume_run", job_handlers.handle_resume_run, may_run=_may_resume)
    registry.register(
        "auto_extract", partial(job_handlers.handle_auto_extract, event_bus=event_bus)
    )
    return registry


def _may_resume(job: Job) -> bool:
    return can_resume(job.session_id)
