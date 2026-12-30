"""The in-memory job queue backend."""

import logging
import threading
import uuid
from datetime import UTC, datetime, timedelta

from hachi.jobs.queue._job import Job, JobQueue, JobResult, JobStatus

logger = logging.getLogger(__name__)


class InMemoryJobQueue(JobQueue):
    """In-memory job queue with no persistence.

    Jobs are lost on process restart. Use ``SQLiteJobQueue`` for jobs that
    must survive a restart.
    """

    def __init__(self) -> None:
        self._jobs: dict[str, Job] = {}
        self._pending_queue: list[str] = []  # job_ids in order
        self._lock = threading.RLock()

    def enqueue(self, job: Job) -> str:
        """Add job to queue."""
        with self._lock:
            if not job.job_id:
                job.job_id = str(uuid.uuid4())
            if not job.scheduled_for:
                job.scheduled_for = datetime.now(UTC).isoformat()
            self._jobs[job.job_id] = job
            self._pending_queue.append(job.job_id)
        logger.debug(f"Enqueued job {job.name} (id={job.job_id})")
        return job.job_id

    def get_pending(self, limit: int = 10) -> list[Job]:
        """Fetch pending jobs."""
        with self._lock:
            return self._due_pending(datetime.now(UTC))[:limit]

    def pending_count(self) -> int:
        """Return how many jobs are pending and due now."""
        with self._lock:
            return len(self._due_pending(datetime.now(UTC)))

    def _due_pending(self, now: datetime) -> list[Job]:
        """Return pending jobs due at *now*, in queue order, without duplicates (lock held)."""
        due: list[Job] = []
        seen: set[str] = set()
        for job_id in self._pending_queue:
            if job_id in seen or job_id not in self._jobs:
                continue
            job = self._jobs[job_id]
            if job.status != JobStatus.PENDING:
                continue

            if job.scheduled_for:
                # An unreadable or timezone-naive time doesn't hold the job back.
                try:
                    scheduled_dt = datetime.fromisoformat(job.scheduled_for)
                    if scheduled_dt > now:
                        continue
                except (ValueError, TypeError):
                    logger.debug(
                        "Job %s has an unusable scheduled_for %r; treating it as due",
                        job_id,
                        job.scheduled_for,
                    )

            due.append(job)
            seen.add(job_id)
        return due

    def get_job(self, job_id: str) -> Job | None:
        """Fetch a job by ID."""
        with self._lock:
            return self._jobs.get(job_id)

    def update_status(
        self, job_id: str, status: JobStatus, result: JobResult | None = None
    ) -> bool:
        """Update job status."""
        with self._lock:
            if job_id not in self._jobs:
                return False

            job = self._jobs[job_id]
            if status == JobStatus.RUNNING and job.status != JobStatus.PENDING:
                return False

            job.status = status
            if result:
                job.result = result
            if status == JobStatus.RUNNING and not job.started_at:
                job.started_at = datetime.now(UTC).isoformat()

            if status in (JobStatus.COMPLETED, JobStatus.FAILED, JobStatus.DEAD_LETTER):
                job.completed_at = datetime.now(UTC).isoformat()

            return True

    def get_recent_jobs(self, limit: int = 50, job_type: str | None = None) -> list[Job]:
        """Fetch recent jobs."""
        with self._lock:
            # Newest insertions first, so jobs with equal timestamps (common on Windows,
            # where the clock is coarse) keep newest-first order through the stable sort.
            jobs = list(reversed(self._jobs.values()))
            if job_type:
                jobs = [j for j in jobs if j.job_type == job_type]
            jobs.sort(key=lambda j: j.created_at, reverse=True)
            return jobs[:limit]

    def find_unfinished(self, handler_name: str) -> list[Job]:
        """Return each job of a handler that runs now or is still to run, at any time."""
        unfinished = (JobStatus.PENDING, JobStatus.RUNNING)
        with self._lock:
            jobs = list(self._jobs.values())
        return [j for j in jobs if j.handler_name == handler_name and j.status in unfinished]

    def get_failed_jobs(self, limit: int = 20) -> list[Job]:
        """Fetch failed jobs."""
        with self._lock:
            failed = [j for j in reversed(self._jobs.values()) if j.status == JobStatus.FAILED]
            failed.sort(key=lambda j: j.completed_at or j.created_at, reverse=True)
            return failed[:limit]

    def cleanup_completed(self, older_than_hours: int = 24) -> int:
        """Remove old completed or terminal-structural-failed jobs.

        DEAD_LETTER jobs are intentionally preserved. They hold state needed for
        re-drive and must only be removed by explicit purge or ``redrive_dead_letter``.
        """
        with self._lock:
            cutoff = datetime.now(UTC) - timedelta(hours=older_than_hours)
            count = 0
            to_delete = []

            for job_id, job in self._jobs.items():
                if job.status in (JobStatus.COMPLETED, JobStatus.FAILED) and job.completed_at:
                    completed_dt = datetime.fromisoformat(job.completed_at)
                    if completed_dt <= cutoff:
                        to_delete.append(job_id)
                        count += 1

            for job_id in to_delete:
                del self._jobs[job_id]
                self._pending_queue = [jid for jid in self._pending_queue if jid != job_id]

        logger.debug(f"Cleaned up {count} old jobs")
        return count

    def redrive_dead_letter(self) -> int:
        """Reset all DEAD_LETTER jobs to PENDING with attempt=0 so they run again.

        Returns:
            The number of jobs re-queued.
        """
        with self._lock:
            count = 0
            for job in self._jobs.values():
                if job.status == JobStatus.DEAD_LETTER:
                    job.status = JobStatus.PENDING
                    job.attempt = 0
                    job.completed_at = None
                    job.scheduled_for = datetime.now(UTC).isoformat()
                    count += 1
        logger.info("InMemoryJobQueue: re-drove %d dead-letter job(s)", count)
        return count

    def discard_pending_func_jobs(self, session_id: str) -> int:
        """Drop the queued in-process callables of a session that has ended."""
        with self._lock:
            gone = {
                job_id
                for job_id, job in self._jobs.items()
                if job.status == JobStatus.PENDING
                and job.func is not None
                and job.session_id == session_id
            }
            for job_id in gone:
                self._jobs.pop(job_id, None)
            self._pending_queue = [i for i in self._pending_queue if i not in gone]
        return len(gone)

    def forget_session(self, session_id: str, message_id: int | None = None) -> int:
        """Delete the jobs that hold text of a session, because the user took it back."""

        def _holds_text(job: Job) -> bool:
            is_done = job.status not in (JobStatus.PENDING, JobStatus.RUNNING)
            if job.job_type == "prefetch" and is_done:
                return True
            if session_id not in (job.session_id, job.payload.get("session_id")):
                return False
            return is_done or message_id in (None, job.payload.get("message_id"))

        with self._lock:
            gone = {job_id for job_id, job in self._jobs.items() if _holds_text(job)}
            self._jobs = {i: job for i, job in self._jobs.items() if i not in gone}
            self._pending_queue = [i for i in self._pending_queue if i not in gone]
        return len(gone)

    def shutdown(self) -> None:
        """Shutdown (no-op for in-memory backend)."""
        with self._lock:
            total = len(self._jobs)
        logger.debug(f"InMemoryJobQueue shutdown: {total} jobs in memory")
