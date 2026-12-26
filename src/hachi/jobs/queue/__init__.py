"""Durable job queue that runs background work as tracked, visible jobs instead of daemon threads.

This module provides a job queue interface and backends:
    - InMemoryJobQueue: fast, no persistence (default for tests)
    - SQLiteJobQueue: durable, survives restarts, supports registry dispatch

Registry dispatch: SQLite jobs store ``handler_name`` + ``payload`` (serializable
dict) instead of a live callable. The ``JobRegistry`` maps names → callables at
worker creation time so jobs survive process restarts.

The resident worker (``ResidentWorkerThread``) drains the queue continuously in the
background; ``_drain_job_queue`` in AgentSession is demoted to a one-shot fallback
used only when no resident worker is running.
"""

from hachi.jobs.queue._job import Job, JobPostponedError, JobQueue, JobResult, JobStatus
from hachi.jobs.queue._memory import InMemoryJobQueue
from hachi.jobs.queue._sqlite import SQLiteJobQueue
from hachi.jobs.queue._worker import JobRegistry, JobWorker, ResidentWorkerThread, report_start

__all__ = [
    "InMemoryJobQueue",
    "Job",
    "JobPostponedError",
    "JobQueue",
    "JobRegistry",
    "JobResult",
    "JobStatus",
    "JobWorker",
    "ResidentWorkerThread",
    "SQLiteJobQueue",
    "report_start",
]
