"""Run queued jobs: the worker, the handler registry, and the resident thread."""

import logging
import threading
import time
from collections.abc import Callable
from contextvars import ContextVar
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Any

from hachi.core.config import RetentionSettings
from hachi.core.events import JOB_RETRY
from hachi.jobs.queue._job import Job, JobPostponedError, JobQueue, JobResult, JobStatus

if TYPE_CHECKING:
    from hachi.core.sessions import SessionStore
    from hachi.core.storage import CheckpointManager

logger = logging.getLogger(__name__)

_LOOKED_AT = 1_000  # How many jobs a worker looks at when the oldest isn't for its process.


# What says that the job of this thread runs now. It is set while a handler works.
_on_start: ContextVar[Callable[[], None] | None] = ContextVar("hachi.on_job_start", default=None)


def report_start() -> None:
    """Say that the current job does its work now, if it was said to wait before.

    A handler that can raise ``JobPostponedError`` calls this once it no longer will.
    """
    start = _on_start.get()
    if start is not None:
        start()


class JobWorker:
    """Executes jobs from the queue with retry logic and event emission.

    Dispatch order:
      1. ``job.func``: a live callable (in-memory only, not durable across restarts).
      2. ``job.handler_name`` resolved via ``registry``: used by SQLiteJobQueue; the
         handler is called with ``**job.payload``.

    Typically driven by a ``ResidentWorkerThread`` in production.
    """

    def __init__(
        self,
        queue: JobQueue,
        on_job_event: Callable[[str, dict[str, Any]], None] | None = None,
        registry: "JobRegistry | None" = None,
        find_chat: Callable[[str], Callable[[str, dict[str, Any]], None] | None] | None = None,
    ) -> None:
        """Create a worker, which runs nothing until ``execute_one`` is called.

        Args:
            queue: Where the jobs are.
            on_job_event: Takes the name and the payload of each event about a job.
            registry: The handlers of the jobs that name one.
            find_chat: Returns what takes the events of the chat with an id, or None if that
                chat isn't open. With it, ``on_job_event`` only gets the events of jobs that
                belong to no chat.
        """
        self.queue = queue
        self.on_job_event = on_job_event or (lambda *_a, **_kw: None)
        self.registry = registry
        self._find_chat = find_chat
        self._running = False
        self._postponed: set[str] = set()  # The jobs that were said to wait, by their ids.

    def execute_one(self) -> bool:
        """Fetch and execute one pending job.

        Returns:
            True if a job was executed, False if queue is empty.
        """
        job = self._next_job()
        if job is None:
            return False

        logger.debug(f"Executing job {job.name} (id={job.job_id})")

        claimed = self.queue.update_status(job.job_id, JobStatus.RUNNING)
        if not claimed:
            return False

        self._report_start(job)
        start_time = datetime.now(UTC)
        result = None

        try:
            if job.func:
                output = job.func(*job.args, **job.kwargs)
            elif (
                job.handler_name
                and self.registry
                and (handler := self.registry.resolve(job.handler_name)) is not None
            ):
                output = self._call(handler, job)
            else:
                # No callable and no registered handler, so the job can never run.
                # Fail immediately without retrying (retries would all hit the same wall).
                duration = (datetime.now(UTC) - start_time).total_seconds()
                result = JobResult(
                    status=JobStatus.FAILED,
                    error=f"Job {job.name!r}: no callable func and handler_name "
                    f"{job.handler_name!r} is not in registry",
                    duration_seconds=duration,
                )
                logger.warning(
                    "Job %r is unexecutable (no func, no handler); failing without retry",
                    job.name,
                )
                self._report(
                    job,
                    "job.failed",
                    {
                        "job_id": job.job_id,
                        "job_name": job.name,
                        "kind": job.job_type,
                        "status": JobStatus.FAILED.value,
                        "label": job.name,
                        "attempt": job.attempt,
                        "error": result.error,
                        "duration_seconds": duration,
                    },
                )
                self.queue.update_status(job.job_id, JobStatus.FAILED, result=result)
                return True
            duration = (datetime.now(UTC) - start_time).total_seconds()
            result = JobResult(
                status=JobStatus.COMPLETED,
                output=output,
                duration_seconds=duration,
            )
            logger.debug(f"Job {job.name} completed in {duration:.2f}s")
            self._report(
                job,
                "job.completed",
                {
                    "job_id": job.job_id,
                    "job_name": job.name,
                    "duration_seconds": duration,
                    "kind": job.job_type,
                    "label": job.name,
                },
            )
        except JobPostponedError as postponed:
            self._postpone(job, postponed)
            return True
        except Exception as e:  # noqa: BLE001 - a job can raise anything; it is retried or dead-lettered
            duration = (datetime.now(UTC) - start_time).total_seconds()
            job.attempt += 1

            if job.attempt < job.max_retries:
                # Retry with backoff
                backoff = job.backoff_base_seconds ** (job.attempt - 1)
                logger.warning(
                    f"Job {job.name} attempt {job.attempt} failed: {e}. "
                    f"Will retry in {backoff:.1f}s"
                )
                self._run_later(job, backoff)
                self._report_wait(job, e, backoff)
            else:
                # Retries exhausted and the handler exists: route to dead-letter so
                # the job is preserved for re-drive rather than silently discarded.
                # (Jobs with no handler can never run, so they stay terminal FAILED.)
                result = JobResult(
                    status=JobStatus.DEAD_LETTER,
                    error=str(e),
                    exception=f"{type(e).__name__}: {e!s}",
                    duration_seconds=duration,
                )
                logger.error(
                    "Job %r moved to dead-letter after %d attempt(s): %s",
                    job.name,
                    job.attempt,
                    e,
                )
                self._report(
                    job,
                    "job.dead_letter",
                    {
                        "job_id": job.job_id,
                        "job_name": job.name,
                        "kind": job.job_type,
                        "status": JobStatus.DEAD_LETTER.value,
                        "label": job.name,
                        "attempt": job.attempt,
                        "error": str(e),
                        "duration_seconds": duration,
                    },
                )

        self._postponed.discard(job.job_id)
        if result:
            self.queue.update_status(job.job_id, result.status, result=result)

        return True

    def _call(self, handler: Callable[..., object], job: Job) -> object:
        """Run a job's handler, which can say that the job no longer waits."""

        def _end_wait() -> None:
            if job.job_id in self._postponed:
                self._postponed.discard(job.job_id)
                self._report_start(job)

        token = _on_start.set(_end_wait)
        try:
            return handler(**job.payload)
        finally:
            _on_start.reset(token)

    def _report(self, job: Job, event_name: str, payload: dict[str, Any]) -> None:
        """Tell the chat that a job works for, or nobody if that chat isn't open."""
        report: Callable[[str, dict[str, Any]], None] | None = self.on_job_event
        if self._find_chat is not None and job.session_id:
            report = self._find_chat(job.session_id)
        if report is not None:
            report(event_name, payload)

    def _report_start(self, job: Job) -> None:
        """Say that a job starts, unless it was said to wait and this can be one more look."""
        if job.job_id in self._postponed:
            return
        self._report(
            job,
            "job.started",
            {
                "job_id": job.job_id,
                "job_name": job.name,
                "job_type": job.job_type,
                "kind": job.job_type,
                "label": job.name,
            },
        )

    def _postpone(self, job: Job, postponed: JobPostponedError) -> None:
        """Try a job later that can't run now, and say so once (BB-730)."""
        if job.job_id not in self._postponed:
            self._postponed.add(job.job_id)
            logger.info("Job %s can't run now: %s", job.name, postponed)
            self._report_wait(job, postponed, postponed.delay_seconds)
        self._run_later(job, postponed.delay_seconds)

    def _report_wait(self, job: Job, reason: Exception, seconds: float) -> None:
        """Say that a job waits for its next try, so it isn't listed as running."""
        self._report(
            job,
            JOB_RETRY,
            {
                "job_id": job.job_id,
                "job_name": job.name,
                "kind": job.job_type,
                "status": JobStatus.PENDING.value,
                "label": job.name,
                "attempt": job.attempt,
                "error": str(reason),
                "backoff_seconds": seconds,
            },
        )

    def _run_later(self, job: Job, delay_seconds: float) -> None:
        """Put a job back into the queue, to run after a delay."""
        job.scheduled_for = (datetime.now(UTC) + timedelta(seconds=delay_seconds)).isoformat()
        # Persist the attempt counter and the time.
        # SQLiteJobQueue exposes update_attempt for this; fall back to
        # update_status for the in-memory backend which tracks it in-object.
        _update_attempt = getattr(self.queue, "update_attempt", None)
        if callable(_update_attempt):
            _update_attempt(job.job_id, job.attempt, job.scheduled_for)
        else:
            self.queue.update_status(job.job_id, JobStatus.PENDING)

    def _next_job(self) -> Job | None:
        """Return the oldest job that this process may run, or None."""
        jobs = self.queue.get_pending(limit=1)
        if self.registry is None or not jobs or self.registry.may_run(jobs[0]):
            return jobs[0] if jobs else None
        return next(filter(self.registry.may_run, self.queue.get_pending(limit=_LOOKED_AT)), None)


class JobRegistry:
    """Maps job handler names to callable implementations.

    Named handlers are registered once at startup; the SQLiteJobQueue stores the
    name + a serializable payload so jobs survive process restarts.
    """

    def __init__(self) -> None:
        self._handlers: dict[str, Callable[..., Any]] = {}
        self._rules: dict[str, Callable[[Job], bool]] = {}

    def register(
        self,
        name: str,
        handler: Callable[..., Any],
        may_run: Callable[[Job], bool] = lambda _job: True,
    ) -> None:
        """Register a handler under ``name``. Overwrites any prior binding.

        Args:
            name: The name that the jobs carry.
            handler: Runs a job, with its payload as keyword arguments.
            may_run: Says whether this process may run a job now. A job that it may not run
                stays in the queue for another process.
        """
        self._handlers[name] = handler
        self._rules[name] = may_run

    def may_run(self, job: Job) -> bool:
        """Return whether this process may run a job now, so it may if it has no rule for it."""
        rule = self._rules.get(job.handler_name)
        return rule is None or rule(job)

    def resolve(self, name: str) -> Callable[..., Any] | None:
        return self._handlers.get(name)

    def __contains__(self, name: object) -> bool:
        return name in self._handlers


class ResidentWorkerThread:
    """Daemon thread that continuously drains a JobQueue via a JobWorker.

    Start once at agent boot; ``AgentSession._drain_job_queue()`` becomes a
    no-op while this thread is running. On shutdown, ``request_stop()`` lets it take
    no further job, and ``stop()`` also waits a short time for the one that runs.

    When the queue is idle (``execute_one`` returns False), the thread also runs
    a periodic retention sweep every ``retention.sweep_interval_seconds`` seconds
    (BB-72): old completed jobs, idempotency keys, interaction-log rows, daily-spend
    rows, and file-edit checkpoints are pruned according to the TTLs in
    ``retention``, which defaults to ``RetentionSettings()``.
    """

    def __init__(
        self,
        worker: JobWorker,
        poll_interval: float = 0.5,
        *,
        session_store: "SessionStore | None" = None,
        checkpoint_manager: "CheckpointManager | None" = None,
        retention: RetentionSettings | None = None,
    ) -> None:
        self._worker = worker
        self._poll_interval = poll_interval
        self._session_store = session_store
        self._checkpoint_manager = checkpoint_manager
        self._retention = retention or RetentionSettings()
        self._last_sweep: float = 0.0  # initialized in _run so first idle fires the sweep
        self._stop_event = threading.Event()
        self._stop_requested_at: float | None = None
        self._thread = threading.Thread(
            target=self._run,
            daemon=True,
            name="hachi-job-worker",
        )

    def start(self) -> None:
        self._thread.start()
        logger.debug("ResidentWorkerThread started")

    def request_stop(self) -> None:
        """Take no further job, without waiting. The jobs that are left stay in the queue.

        A signal handler can call this, because it takes no lock that a job can hold.
        """
        if self._stop_requested_at is None:
            self._stop_requested_at = time.monotonic()
            self._stop_event.set()

    def stop(self, timeout: float = 2.0) -> None:
        """Take no further job, and wait for the one that runs.

        A job can end the agent that runs it. Then this returns at once, and the thread
        ends after that job (BB-680).

        Args:
            timeout: How long to wait at most, counted from the first request to stop. So
                threads that were all asked before share the time (BB-584).
        """
        self.request_stop()
        if threading.current_thread() is self._thread:
            return
        asked_at = self._stop_requested_at or time.monotonic()
        self._thread.join(timeout=max(0.0, asked_at + timeout - time.monotonic()))
        logger.debug("ResidentWorkerThread stopped (alive=%s)", self._thread.is_alive())

    @property
    def is_running(self) -> bool:
        return self._thread.is_alive()

    def _run(self) -> None:
        self._last_sweep = time.monotonic()
        # An agent that started too late for a Hachi that stops ends in this time (BB-583).
        self._stop_event.wait(self._poll_interval)
        while not self._stop_event.is_set():
            try:
                ran = self._worker.execute_one()
                if not ran:
                    self._stop_event.wait(self._poll_interval)
                    self._maybe_sweep()
            except Exception:
                logger.exception("ResidentWorkerThread: uncaught error in execute_one")
                self._stop_event.wait(self._poll_interval)
                self._maybe_sweep()  # keep sweep ticking even when the job path errors

    def _maybe_sweep(self) -> None:
        now = time.monotonic()
        if now - self._last_sweep < self._retention.sweep_interval_seconds:
            return
        self._last_sweep = now
        self._do_sweep()

    def _sweep_steps(self) -> list[tuple[Callable[[], int], str, str]]:
        """Return each retention step as (prune, pruned message, error message).

        A step whose store wasn't given is left out.
        """
        r = self._retention
        queue = self._worker.queue
        steps: list[tuple[Callable[[], int], str, str]] = [
            (
                lambda: queue.cleanup_completed(older_than_hours=r.jobs_retention_hours),
                "RetentionSweep: pruned %d completed job(s)",
                "RetentionSweep: error cleaning up jobs",
            )
        ]
        store = self._session_store
        if store is not None:
            steps += [
                (
                    lambda: store.cleanup_idempotency_keys(
                        older_than_hours=r.idempotency_key_retention_hours
                    ),
                    "RetentionSweep: pruned %d idempotency key(s)",
                    "RetentionSweep: error cleaning up idempotency keys",
                ),
                (
                    lambda: store.cleanup_interaction_log(
                        older_than_days=r.interaction_log_retention_days
                    ),
                    "RetentionSweep: pruned %d interaction_log row(s)",
                    "RetentionSweep: error cleaning up interaction log",
                ),
                (
                    lambda: store.cleanup_daily_spend(older_than_days=r.daily_spend_retention_days),
                    "RetentionSweep: pruned %d daily_spend row(s)",
                    "RetentionSweep: error cleaning up daily spend",
                ),
            ]
        checkpoints = self._checkpoint_manager
        if checkpoints is not None:
            steps.append(
                (
                    lambda: checkpoints.prune_old_snapshots(
                        older_than_days=r.checkpoint_retention_days
                    ),
                    "RetentionSweep: pruned %d old checkpoint(s)",
                    "RetentionSweep: error pruning checkpoints",
                )
            )
        return steps

    def _do_sweep(self) -> None:
        """Run all retention-cleanup routines (BB-72).

        Each step is a boundary: one that fails is logged and the rest still run.
        """
        for prune, pruned_message, error_message in self._sweep_steps():
            try:
                n = prune()
                if n:
                    logger.info(pruned_message, n)
            except Exception:
                logger.exception(error_message)
