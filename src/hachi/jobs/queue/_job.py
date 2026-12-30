"""The job model and the interface every job queue backend implements."""

import sqlite3
from abc import ABC, abstractmethod
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from enum import StrEnum
from typing import Any

from hachi.core.errors import HachiError


class JobStatus(StrEnum):
    """Job lifecycle states."""

    PENDING = "pending"  # Queued, waiting to execute
    RUNNING = "running"  # Currently executing
    COMPLETED = "completed"  # Successfully finished
    FAILED = "failed"  # Structurally unexecutable (terminal, no handler)
    DEAD_LETTER = "dead_letter"  # Retry-exhausted but handler exists; re-driveable
    CANCELLED = "cancelled"  # Explicitly cancelled


class JobPostponedError(HachiError):
    """Raised by a handler that did nothing yet, because the job can't run now.

    The job runs again later, as often as necessary. That isn't a failed attempt.
    """

    def __init__(self, reason: str, delay_seconds: float) -> None:
        """Say why the job can't run now, and when to try again.

        Args:
            reason: Why it can't run.
            delay_seconds: How long to wait.
        """
        super().__init__(reason)
        self.delay_seconds = delay_seconds


@dataclass(slots=True)
class JobResult:
    """Outcome of a job execution."""

    status: JobStatus
    output: Any | None = None
    error: str | None = None
    exception: str | None = None
    duration_seconds: float = 0.0


@dataclass(slots=True)
class Job:
    """A single unit of work in the queue."""

    job_id: str
    name: str
    status: JobStatus = JobStatus.PENDING

    # Callable-based dispatch (in-memory only, not persisted to SQLite)
    func: Callable[..., Any] | None = field(default=None, repr=False)
    args: tuple[Any, ...] = field(default_factory=tuple)
    kwargs: dict[str, Any] = field(default_factory=dict)

    # Registry-based dispatch (serializable, used by SQLiteJobQueue)
    handler_name: str = ""
    payload: dict[str, Any] = field(default_factory=dict)

    # Retry logic
    attempt: int = 0
    max_retries: int = 3
    backoff_base_seconds: float = 2.0

    # Timing
    created_at: str = field(default_factory=lambda: datetime.now(UTC).isoformat())
    started_at: str | None = None
    completed_at: str | None = None
    scheduled_for: str | None = None

    # Results
    result: JobResult | None = None

    # Metadata (for audit/routing)
    session_id: str | None = None
    turn_id: str | None = None
    job_type: str = "background"  # "background", "prefetch", "sync", "persist", "delegate"

    def to_dict(self) -> dict[str, Any]:
        """Serialize job to dict (excluding the callable func)."""
        return {
            "job_id": self.job_id,
            "name": self.name,
            "status": self.status.value,
            "handler_name": self.handler_name,
            "payload": self.payload,
            "attempt": self.attempt,
            "max_retries": self.max_retries,
            "created_at": self.created_at,
            "started_at": self.started_at,
            "completed_at": self.completed_at,
            "scheduled_for": self.scheduled_for,
            "result": {
                "status": self.result.status.value,
                "output": str(self.result.output)[:500] if self.result.output else None,
                "error": self.result.error,
                "duration_seconds": self.result.duration_seconds,
            }
            if self.result
            else None,
            "session_id": self.session_id,
            "turn_id": self.turn_id,
            "job_type": self.job_type,
        }


def count_pending_jobs(conn: sqlite3.Connection, instance_id: str) -> int:
    """Return how many jobs are pending and due now for the queue *instance_id*.

    Args:
        conn: Open connection to the jobs database.
        instance_id: The queue instance that owns func jobs.
    """
    now = datetime.now(UTC).isoformat()
    row = conn.execute(
        "SELECT COUNT(*) FROM jobs WHERE status = 'pending' "
        "AND (scheduled_for IS NULL OR scheduled_for <= ?) "
        "AND (owner_id = '' OR owner_id = ?)",
        (now, instance_id),
    ).fetchone()
    return int(row[0]) if row is not None else 0


class JobQueue(ABC):
    """Abstract interface for a durable job queue backend."""

    @abstractmethod
    def enqueue(self, job: Job) -> str:
        """Add a job to the queue.

        Args:
            job: The job to enqueue

        Returns:
            The job ID
        """

    @abstractmethod
    def get_pending(self, limit: int = 10) -> list[Job]:
        """Fetch up to `limit` pending jobs."""

    @abstractmethod
    def get_job(self, job_id: str) -> Job | None:
        """Fetch a job by ID."""

    @abstractmethod
    def update_status(
        self, job_id: str, status: JobStatus, result: JobResult | None = None
    ) -> bool:
        """Update a job's status and optionally set its result.

        Returns:
            True if updated, False if job not found
        """

    @abstractmethod
    def get_recent_jobs(self, limit: int = 50, job_type: str | None = None) -> list[Job]:
        """Fetch recent jobs, optionally filtered by type."""

    @abstractmethod
    def find_unfinished(self, handler_name: str) -> list[Job]:
        """Return each job of a handler that runs now or is still to run, at any time."""

    @abstractmethod
    def get_failed_jobs(self, limit: int = 20) -> list[Job]:
        """Fetch failed jobs for debugging/recovery."""

    @abstractmethod
    def cleanup_completed(self, older_than_hours: int = 24) -> int:
        """Remove completed/failed jobs older than N hours. Returns count removed.

        DEAD_LETTER jobs are NOT removed by this method. They persist until
        explicitly re-driven or purged.
        """

    @abstractmethod
    def redrive_dead_letter(self) -> int:
        """Reset all DEAD_LETTER jobs to PENDING (attempt=0) so they run again.

        Returns:
            The number of jobs re-queued.
        """

    def discard_pending_func_jobs(self, session_id: str) -> int:
        """Drop the queued in-process callables of a session that has ended.

        Args:
            session_id: The session whose queued callables are no longer useful.

        Returns:
            How many jobs were dropped.
        """
        return 0

    @abstractmethod
    def forget_session(self, session_id: str, message_id: int | None = None) -> int:
        """Delete the jobs that hold text of a session, because the user took it back.

        Finished recall jobs of other sessions go too, because their results can repeat it.

        Args:
            session_id: The session, as in the jobs' payload.
            message_id: Keep the unfinished jobs that are about other messages.

        Returns:
            How many jobs were deleted.
        """

    @abstractmethod
    def shutdown(self) -> None:
        """Graceful shutdown (flush pending work if durable backend)."""
