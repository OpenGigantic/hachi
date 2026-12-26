"""Queue the search for lasting facts in what the user typed.

The job goes on the durable queue, so it survives a restart, and a failure shows up in the
list of failed jobs. ``retry_extract_fact`` runs it.
"""

from __future__ import annotations

import logging
from datetime import UTC, datetime
from typing import TYPE_CHECKING

from hachi.core.memory._own_text import without_files

if TYPE_CHECKING:
    from hachi.core.memory._fact_sources import FactSource
    from hachi.jobs.queue import JobQueue

logger = logging.getLogger(__name__)

# Shorter messages, such as "ok thanks", hold no fact. Counted in bytes, because a few
# characters of Chinese or Hindi can say as much as a sentence.
_MIN_BYTES = 10
# After 1, 10, 100, 1,000, and 10,000 seconds, so a provider can be down for three hours.
_TRIES = 6
_BACKOFF_SECONDS = 10.0


def queue_fact_job(
    queue: JobQueue, typed: str, *, source: FactSource, provider_id: str, has_reminder: bool
) -> None:
    """Queue one message for fact extraction.

    Args:
        queue: The durable queue.
        typed: The message. The text of attached files is left out.
        source: Where it was typed, which each fact names.
        provider_id: The model provider that may read it (BB-1350).
        has_reminder: Whether Hachi changed a schedule because of it.
    """
    from hachi.jobs.queue import Job, JobStatus

    text = without_files(typed).strip()
    if len(text.encode()) < _MIN_BYTES:
        return
    job = Job(
        job_id="",  # The queue assigns it.
        name="fact_extraction",
        handler_name="extract_fact",
        payload={
            "session_id": source.session_id,
            "message_id": source.message_id,
            "text": text,
            "provider_id": provider_id,
            "said_on": datetime.now(UTC).astimezone().date().isoformat(),
            "has_reminder": has_reminder,
        },
        status=JobStatus.PENDING,
        session_id=source.session_id,
        job_type="sync",
        max_retries=_TRIES,
        backoff_base_seconds=_BACKOFF_SECONDS,
    )
    try:
        logger.debug("Queued fact extraction job %s", queue.enqueue(job))
    except Exception:
        # Boundary: a turn that was answered must not fail because of its background work.
        logger.exception("Failed to queue a fact extraction job")
