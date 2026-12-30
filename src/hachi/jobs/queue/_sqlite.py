"""The SQLite job queue backend, the durable store for ``jobs.db``."""

import json
import logging
import sqlite3
import threading
import uuid
from collections.abc import Callable, Generator
from contextlib import ExitStack, contextmanager
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from hachi.core.storage import file_lock
from hachi.jobs.queue._job import Job, JobQueue, JobResult, JobStatus, count_pending_jobs

logger = logging.getLogger(__name__)

_SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS jobs (
    job_id              TEXT PRIMARY KEY,
    name                TEXT NOT NULL,
    handler_name        TEXT NOT NULL DEFAULT '',
    payload             TEXT NOT NULL DEFAULT '{}',
    status              TEXT NOT NULL DEFAULT 'pending',
    attempt             INTEGER NOT NULL DEFAULT 0,
    max_retries         INTEGER NOT NULL DEFAULT 3,
    backoff_base_secs   REAL NOT NULL DEFAULT 2.0,
    job_type            TEXT NOT NULL DEFAULT 'background',
    session_id          TEXT,
    turn_id             TEXT,
    owner_id            TEXT NOT NULL DEFAULT '',
    claim_slot          INTEGER,
    created_at          TEXT NOT NULL,
    started_at          TEXT,
    completed_at        TEXT,
    scheduled_for       TEXT,
    result_status       TEXT,
    result_output       TEXT,
    result_error        TEXT,
    result_duration     REAL
);
CREATE INDEX IF NOT EXISTS idx_jobs_status ON jobs (status);
"""
# Results of finished recall jobs can repeat what any session said.
_FORGET = """
DELETE FROM jobs WHERE (job_type = 'prefetch' AND status NOT IN ('pending', 'running'))
OR (:session IN (session_id, json_extract(payload, '$.session_id')) AND (
    :message IS NULL OR status NOT IN ('pending', 'running')
    OR json_extract(payload, '$.message_id') = :message))
"""


def _default_db_path() -> Path:
    from hachi.core.config import get_hachi_paths
    from hachi.jobs.queue._migration import migrate_legacy_jobs_db

    paths = get_hachi_paths()
    db_path = paths.jobs_db
    db_path.parent.mkdir(parents=True, exist_ok=True)
    migrate_legacy_jobs_db(db_path, paths.legacy_jobs_db_candidates())
    return db_path


class SQLiteJobQueue(JobQueue):
    """SQLite-backed durable job queue.

    Jobs with ``handler_name`` set survive process restarts: on boot,
    ``_recover_running()`` resets orphaned RUNNING jobs to PENDING so the resident
    worker picks them up again.

    Jobs with only ``func`` set are stored but cannot be re-executed after a
    restart (the callable is not persisted). They complete normally within the
    same process.

    Func-job ownership: every instance stamps a unique ``_instance_id`` onto the
    ``owner_id`` column of the func-based rows it enqueues (handler-name rows are
    left unowned, ``owner_id=''``, so any worker may run them via the shared
    :class:`JobRegistry`). ``get_pending`` only returns unowned rows or rows this
    instance owns. This prevents a *sibling* instance over the same DB file (the
    gateway boots one ``SQLiteJobQueue`` per agent) from claiming a func job whose
    callable lives only in another instance's in-process side-table and then
    false-failing it with "no callable func and handler_name '' is not in registry".

    Named jobs record a separate claim slot while running. A queue holds an
    OS lock for its slot, so opening a sibling cannot reclaim its work. Pass
    ``recover=False`` for administrative commands that do not run a worker.

    A single persistent ``sqlite3.Connection`` is opened in ``__init__`` and
    reused for all operations, which avoids 2+ open/close cycles per second from
    the resident worker's 0.5 s poll interval.  All access is serialized
    through ``self._lock`` (a re-entrant lock so nested acquisitions within the same
    thread, e.g. ``enqueue`` → ``_conn``, are safe).  Call ``shutdown()`` to close
    the connection cleanly.
    """

    def __init__(self, db_path: Path | None = None, *, recover: bool = True) -> None:
        self._db_path = db_path or _default_db_path()
        # Per-instance identity used to scope func-based jobs to their enqueuing
        # instance (see class docstring). Handler-name jobs are left unowned.
        self._instance_id = uuid.uuid4().hex
        # A single persistent connection; all access serialized via _lock.
        # check_same_thread=False is safe because _lock guarantees mutual exclusion.
        self._lock = threading.RLock()
        self._db_conn: sqlite3.Connection = sqlite3.connect(
            str(self._db_path), timeout=10, check_same_thread=False
        )
        self._db_conn.row_factory = sqlite3.Row
        # WAL mode: allows readers to run concurrently with a writer, which
        # matters because the resident worker thread and the main thread both
        # access the queue.  SET HERE before _init_db so the pragma takes effect
        # before any schema writes.  Safe to call on an existing DB: WAL is
        # sticky and survives restarts.
        with file_lock(self._db_path):  # Another process may be creating it now (BB-1428).
            self._db_conn.execute("PRAGMA journal_mode=WAL")
            # NORMAL durability: can lose the last committed transaction on an OS
            # crash, which is acceptable for ephemeral jobs (prefetch/title/facts)
            # that are meaningless after a restart anyway (see _recover_running).
            self._db_conn.execute("PRAGMA synchronous=NORMAL")
            self._db_conn.execute("PRAGMA secure_delete=ON")  # Overwrite deleted text on disk.
            self._init_db()
        # In-process side-table for callable (``func``) jobs. SQLite cannot persist a
        # live callable, so func-based jobs are dispatched in-process only, the same
        # model InMemoryJobQueue already uses. The SQLite row still records the job for
        # visibility/audit; the callable is re-attached from here when the worker reads
        # the (func-less) row back. Keyed by job_id, cleared on terminal state, and not
        # durable across a restart: ephemeral work (prefetch/title/fact-extraction) that
        # closes over live runtime state (vault/session) is meaningless after a restart
        # and is failed by ``_recover_running`` instead of silently re-run.
        self._func_table: dict[str, tuple[Callable[..., Any], tuple[Any, ...], dict[str, Any]]] = {}
        self._claims = ExitStack()
        self._claim_slot: int | None = None
        self._claimed_started_at: dict[str, str] = {}
        self._closed = False
        recovered = self._recover_running() if recover else 0
        if recovered:
            logger.info("SQLiteJobQueue: reset %d stale RUNNING jobs to PENDING", recovered)

    # ------------------------------------------------------------------
    # Internal helpers
    # ------------------------------------------------------------------

    @contextmanager
    def _conn(self) -> Generator[sqlite3.Connection, None, None]:
        """Yield the persistent connection under the queue lock.

        Commits on clean exit and rolls back on exception, without the overhead of
        opening a connection per call.
        The lock is re-entrant (RLock) so callers that already hold it (e.g.
        ``enqueue``) can call ``_conn()`` without deadlocking.
        """
        with self._lock:
            try:
                yield self._db_conn
                self._db_conn.commit()
            except Exception:
                self._db_conn.rollback()
                raise

    @contextmanager
    def _post_shutdown_conn(self) -> Generator[sqlite3.Connection | None, None, None]:
        """Open a short-lived connection for an in-flight job finishing after shutdown."""
        if str(self._db_path) == ":memory:" or not self._db_path.exists():
            yield None
            return
        conn = sqlite3.connect(str(self._db_path), timeout=10)
        try:
            yield conn
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()

    def _init_db(self) -> None:
        with self._conn() as conn:
            conn.executescript(_SCHEMA_SQL)
            # Migration: add owner_id to a pre-existing DB created before func-job
            # ownership was introduced. ALTER ADD COLUMN is a no-op-safe one-shot.
            conn.execute("BEGIN IMMEDIATE")
            cols = {row[1] for row in conn.execute("PRAGMA table_info(jobs)").fetchall()}
            if "owner_id" not in cols:
                conn.execute("ALTER TABLE jobs ADD COLUMN owner_id TEXT NOT NULL DEFAULT ''")

            if "claim_slot" not in cols:
                conn.execute("ALTER TABLE jobs ADD COLUMN claim_slot INTEGER")

    def _slot_path(self, slot: int) -> Path:
        return self._db_path.with_name(f"{self._db_path.name}.worker-{slot}")

    def _reserve_slot(self, conn: sqlite3.Connection) -> int:
        """Hold a reusable process lock until shutdown or process exit."""
        if self._claim_slot is None:
            # A dead worker's slot may still have claims awaiting recovery. Do
            # not inherit those claims if the worker exited after our startup.
            taken = {
                row[0]
                for row in conn.execute(
                    "SELECT DISTINCT claim_slot FROM jobs WHERE status = 'running'"
                )
            }
            slot = 0
            while True:
                if slot not in taken:
                    try:
                        self._claims.enter_context(file_lock(self._slot_path(slot), blocking=False))
                    except BlockingIOError:
                        pass
                    else:
                        self._claim_slot = slot
                        return slot
                slot += 1
        return self._claim_slot

    def _recover_running(self) -> int:
        with self._conn() as conn:
            # Serialize the liveness check with claims. The OS releases a dead
            # worker's lock even when its handler never returned.
            conn.execute("BEGIN IMMEDIATE")
            recovered = 0
            slots = conn.execute(
                "SELECT DISTINCT claim_slot FROM jobs "
                "WHERE status = 'running' AND handler_name != ''"
            ).fetchall()
            for (slot,) in slots:
                with ExitStack() as probe:
                    if slot is not None:
                        try:
                            probe.enter_context(file_lock(self._slot_path(slot), blocking=False))
                        except BlockingIOError:
                            continue
                    recovered += conn.execute(
                        "UPDATE jobs SET status = 'pending', started_at = NULL, claim_slot = NULL "
                        "WHERE status = 'running' AND handler_name != '' AND claim_slot IS ?",
                        (slot,),
                    ).rowcount

            # Sweep crash-orphaned func-only rows. Live func jobs run in
            # milliseconds, so any func-only row still pending/running after an
            # hour belongs to a process that is gone. Deleting (not failing) keeps
            # the job header and "Needs attention" list clean; these are internal
            # background jobs with no user action. Fresh sibling-instance func jobs
            # are younger than the cutoff AND invisible to us via the owner_id
            # filter in get_pending(), so they are never touched here.
            cutoff = (datetime.now(UTC) - timedelta(hours=1)).isoformat()
            conn.execute(
                "DELETE FROM jobs "
                "WHERE (handler_name IS NULL OR handler_name = '') "
                "AND status IN ('pending', 'running') AND created_at < ?",
                (cutoff,),
            )

            # One-time cleanup of historical structural false-failures (rows the
            # pre-ownership bug produced) so they stop cluttering the UI on upgrade.
            conn.execute(
                "DELETE FROM jobs WHERE status = 'failed' "
                "AND (result_error LIKE '%no callable func%' "
                "OR result_error LIKE 'Discarded on recovery%')"
            )
            return recovered

    def _row_to_job(self, row: sqlite3.Row) -> Job:
        payload_raw = row["payload"] or "{}"
        try:
            payload = json.loads(payload_raw)
        except ValueError:
            payload = {}

        result: JobResult | None = None
        if row["result_status"]:
            result = JobResult(
                status=JobStatus(row["result_status"]),
                output=row["result_output"],
                error=row["result_error"],
                duration_seconds=float(row["result_duration"] or 0.0),
            )

        job = Job(
            job_id=row["job_id"],
            name=row["name"],
            handler_name=row["handler_name"] or "",
            payload=payload,
            status=JobStatus(row["status"]),
            attempt=int(row["attempt"]),
            max_retries=int(row["max_retries"]),
            backoff_base_seconds=float(row["backoff_base_secs"]),
            job_type=row["job_type"] or "background",
            session_id=row["session_id"],
            turn_id=row["turn_id"],
            created_at=row["created_at"],
            started_at=row["started_at"],
            completed_at=row["completed_at"],
            scheduled_for=row["scheduled_for"],
            result=result,
        )
        # Re-attach an in-process callable recorded by enqueue() so the worker can
        # dispatch via job.func, exactly as it would for an InMemoryJobQueue job.
        with self._lock:
            func_entry = self._func_table.get(job.job_id)
        if func_entry is not None:
            job.func, job.args, job.kwargs = func_entry
        return job

    # ------------------------------------------------------------------
    # JobQueue interface
    # ------------------------------------------------------------------

    def enqueue(self, job: Job) -> str:
        with self._lock:
            if not job.job_id:
                job.job_id = str(uuid.uuid4())
            if not job.scheduled_for:
                job.scheduled_for = datetime.now(UTC).isoformat()
            # Retain a callable (func) job in the in-process side-table so the worker
            # can dispatch it after reading the (func-less) row back from SQLite.
            # Func jobs are stamped with this instance's owner_id so a sibling
            # instance over the same DB never claims a callable it does not hold.
            # Handler-name jobs stay unowned (''), so any worker may run them.
            if job.func is not None:
                self._func_table[job.job_id] = (job.func, job.args, job.kwargs)
                owner_id = self._instance_id
            else:
                owner_id = ""
            with self._conn() as conn:
                conn.execute(
                    """
                    INSERT INTO jobs (
                        job_id, name, handler_name, payload, status, attempt, max_retries,
                        backoff_base_secs, job_type, session_id, turn_id, owner_id,
                        created_at, scheduled_for
                    ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)
                    """,
                    (
                        job.job_id,
                        job.name,
                        job.handler_name,
                        json.dumps(job.payload),
                        job.status.value,
                        job.attempt,
                        job.max_retries,
                        job.backoff_base_seconds,
                        job.job_type,
                        job.session_id,
                        job.turn_id,
                        owner_id,
                        job.created_at,
                        job.scheduled_for,
                    ),
                )
            logger.debug("SQLiteJobQueue: enqueued %s (id=%s)", job.name, job.job_id)
            return job.job_id

    def get_pending(self, limit: int = 10) -> list[Job]:
        now_str = datetime.now(UTC).isoformat()
        # Only consider unowned rows (handler-name jobs, runnable by any worker)
        # or func jobs this instance owns (callable present in our side-table).
        # Excluding sibling-owned func rows at the SQL level avoids both stealing
        # them and starving our own runnable rows behind an un-dispatchable one.
        with self._lock:
            if self._closed:
                return []
            with self._conn() as conn:
                rows = conn.execute(
                    """
                    SELECT * FROM jobs
                    WHERE status = 'pending'
                      AND (scheduled_for IS NULL OR scheduled_for <= ?)
                      AND (owner_id = '' OR owner_id = ?)
                    ORDER BY created_at ASC
                    LIMIT ?
                    """,
                    (now_str, self._instance_id, limit),
                ).fetchall()
        return [self._row_to_job(r) for r in rows]

    def pending_count(self) -> int:
        """Return how many jobs are pending and due now for this queue instance."""
        if self._closed:
            return 0
        with self._conn() as conn:
            return count_pending_jobs(conn, self._instance_id)

    def get_job(self, job_id: str) -> Job | None:
        with self._conn() as conn:
            row = conn.execute("SELECT * FROM jobs WHERE job_id = ?", (job_id,)).fetchone()
        return self._row_to_job(row) if row else None

    def _persist_status_after_shutdown(
        self, job_id: str, status: JobStatus, result: JobResult | None, now_str: str
    ) -> bool:
        """Save an in-flight job's terminal state without clobbering a newer claim."""
        claimed = self._claimed_started_at.pop(job_id, None)
        with self._post_shutdown_conn() as conn:
            if conn is None:
                return False
            if result:
                out = str(result.output)[:500] if result.output else None
                fields = (status.value, now_str, result.status.value, out, result.error)
                cur = conn.execute(
                    "UPDATE jobs SET status = ?, claim_slot = NULL, completed_at = ?, "
                    "result_status = ?, result_output = ?, result_error = ?, result_duration = ? "
                    "WHERE job_id = ? AND ((? IS NOT NULL AND status = 'running' "
                    "AND started_at = ?) OR (status = 'pending' AND started_at IS NULL))",
                    (*fields, result.duration_seconds, job_id, claimed, claimed),
                )
            else:
                cur = conn.execute(
                    "UPDATE jobs SET status = ?, claim_slot = NULL WHERE job_id = ? "
                    "AND ((? IS NOT NULL AND status = 'running' AND started_at = ?) "
                    "OR (status = 'pending' AND started_at IS NULL))",
                    (status.value, job_id, claimed, claimed),
                )
            return cur.rowcount > 0

    def update_status(
        self, job_id: str, status: JobStatus, result: JobResult | None = None
    ) -> bool:
        now_str = datetime.now(UTC).isoformat()
        with self._lock:
            if self._closed:
                if status == JobStatus.RUNNING:
                    return False
                return self._persist_status_after_shutdown(job_id, status, result, now_str)
            with self._conn() as conn:
                # Only transition PENDING → RUNNING to avoid double-claiming
                if status == JobStatus.RUNNING:
                    conn.execute("BEGIN IMMEDIATE")
                    slot = None if job_id in self._func_table else self._reserve_slot(conn)
                    cur = conn.execute(
                        """
                        UPDATE jobs SET status = ?, started_at = ?, claim_slot = ?
                        WHERE job_id = ? AND status = 'pending'
                        """,
                        (status.value, now_str, slot, job_id),
                    )
                    if cur.rowcount == 0:
                        return False
                    self._claimed_started_at[job_id] = now_str
                elif result:
                    conn.execute(
                        """
                        UPDATE jobs SET
                            status = ?,
                            claim_slot = NULL,
                            completed_at = ?,
                            result_status = ?,
                            result_output = ?,
                            result_error = ?,
                            result_duration = ?
                        WHERE job_id = ?
                        """,
                        (
                            status.value,
                            now_str,
                            result.status.value,
                            str(result.output)[:500] if result.output else None,
                            result.error,
                            result.duration_seconds,
                            job_id,
                        ),
                    )
                    self._claimed_started_at.pop(job_id, None)
                else:
                    conn.execute(
                        "UPDATE jobs SET status = ?, claim_slot = NULL WHERE job_id = ?",
                        (status.value, job_id),
                    )
                    self._claimed_started_at.pop(job_id, None)
                # A terminal or dead-lettered job no longer needs its callable retained.
                if status in (
                    JobStatus.COMPLETED,
                    JobStatus.FAILED,
                    JobStatus.DEAD_LETTER,
                    JobStatus.CANCELLED,
                ):
                    self._func_table.pop(job_id, None)
                return True

    def update_attempt(self, job_id: str, attempt: int, scheduled_for: str) -> None:
        """Persist a retry attempt and its backoff timestamp."""
        with self._lock:
            claimed_started_at = self._claimed_started_at.pop(job_id, None)
            if self._closed:
                with self._post_shutdown_conn() as conn:
                    if conn is not None:
                        conn.execute(
                            "UPDATE jobs SET attempt = ?, scheduled_for = ?, status = 'pending', "
                            "started_at = NULL, claim_slot = NULL WHERE job_id = ? "
                            "AND ((? IS NOT NULL AND status = 'running' AND started_at = ?) "
                            "OR (status = 'pending' AND started_at IS NULL))",
                            (
                                attempt,
                                scheduled_for,
                                job_id,
                                claimed_started_at,
                                claimed_started_at,
                            ),
                        )
                return
            with self._conn() as conn:
                conn.execute(
                    "UPDATE jobs SET attempt = ?, scheduled_for = ?, status = 'pending', "
                    "claim_slot = NULL WHERE job_id = ?",
                    (attempt, scheduled_for, job_id),
                )

    def get_recent_jobs(self, limit: int = 50, job_type: str | None = None) -> list[Job]:
        if job_type:
            with self._conn() as conn:
                rows = conn.execute(
                    "SELECT * FROM jobs WHERE job_type = ? "
                    "ORDER BY created_at DESC, rowid DESC LIMIT ?",
                    (job_type, limit),
                ).fetchall()
        else:
            with self._conn() as conn:
                rows = conn.execute(
                    "SELECT * FROM jobs ORDER BY created_at DESC, rowid DESC LIMIT ?", (limit,)
                ).fetchall()
        return [self._row_to_job(r) for r in rows]

    def find_unfinished(self, handler_name: str) -> list[Job]:
        with self._conn() as conn:
            rows = conn.execute(
                "SELECT * FROM jobs WHERE handler_name = ? AND status IN ('pending', 'running')",
                (handler_name,),
            ).fetchall()
        return [self._row_to_job(r) for r in rows]

    def get_failed_jobs(self, limit: int = 20) -> list[Job]:
        with self._conn() as conn:
            rows = conn.execute(
                "SELECT * FROM jobs WHERE status = 'failed' "
                "ORDER BY completed_at DESC, rowid DESC LIMIT ?",
                (limit,),
            ).fetchall()
        return [self._row_to_job(r) for r in rows]

    def cleanup_completed(self, older_than_hours: int = 24) -> int:
        """Remove completed or terminal-structural-failed jobs older than N hours.

        DEAD_LETTER jobs are intentionally excluded. They hold state needed for
        re-drive and must only be removed by explicit purge or ``redrive_dead_letter``.
        """
        cutoff = (datetime.now(UTC) - timedelta(hours=older_than_hours)).isoformat()
        with self._lock:
            if self._closed:
                return 0
            with self._conn() as conn:
                cur = conn.execute(
                    """
                    DELETE FROM jobs
                    WHERE status IN ('completed', 'failed', 'cancelled')
                      AND completed_at IS NOT NULL
                      AND completed_at <= ?
                    """,
                    (cutoff,),
                )
                count = int(cur.rowcount)
        logger.debug("SQLiteJobQueue: cleaned up %d old jobs", count)
        return count

    def redrive_dead_letter(self) -> int:
        """Reset all DEAD_LETTER rows to PENDING with attempt=0 so they run again.

        The ``completed_at`` and ``result_*`` columns are cleared so the job looks
        fresh to the worker.  Returns the count of rows updated.
        """
        with self._conn() as conn:
            cur = conn.execute(
                """
                UPDATE jobs
                SET status = 'pending',
                    attempt = 0,
                    completed_at = NULL,
                    scheduled_for = ?,
                    result_status = NULL,
                    result_output = NULL,
                    result_error = NULL,
                    result_duration = NULL
                WHERE status = 'dead_letter'
                """,
                (datetime.now(UTC).isoformat(),),
            )
            count = int(cur.rowcount)
        logger.info("SQLiteJobQueue: re-drove %d dead-letter job(s)", count)
        return count

    def discard_pending_func_jobs(self, session_id: str) -> int:
        """Drop the queued in-process callables of a session that has ended."""
        with self._lock:
            if self._closed:
                return 0
            with self._conn() as conn:
                rows = conn.execute(
                    "SELECT job_id FROM jobs WHERE status = 'pending' AND owner_id = ? "
                    "AND handler_name = '' AND (session_id = ? "
                    "OR json_extract(payload, '$.session_id') = ?)",
                    (self._instance_id, session_id, session_id),
                ).fetchall()
                job_ids = [str(row[0]) for row in rows]
                for job_id in job_ids:
                    conn.execute("DELETE FROM jobs WHERE job_id = ?", (job_id,))
            for job_id in job_ids:
                self._func_table.pop(job_id, None)
        return len(job_ids)

    def forget_session(self, session_id: str, message_id: int | None = None) -> int:
        """Delete the jobs that hold text of a session, because the user took it back."""
        with self._conn() as conn:
            deleted = conn.execute(_FORGET, {"session": session_id, "message": message_id})
        with self._conn() as conn:  # The write-ahead log holds the text too.
            conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        return int(deleted.rowcount)

    def shutdown(self) -> None:
        with self._lock:
            if self._closed:
                return
            # Best-effort: drop our own un-drained func jobs so they do not linger
            # as zombie rows after we exit (their callable dies with this process).
            # Handler-name jobs (owner_id='') are left for other/future workers.
            try:
                with self._conn() as conn:
                    conn.execute(
                        "DELETE FROM jobs WHERE owner_id = ? AND status IN ('pending', 'running')",
                        (self._instance_id,),
                    )
            except sqlite3.Error:
                logger.debug("SQLiteJobQueue: could not drop owned jobs on shutdown", exc_info=True)
            self._claims.close()
            self._claim_slot = None
            self._func_table.clear()
            try:
                self._db_conn.close()
            except sqlite3.Error:
                logger.debug("SQLiteJobQueue: could not close %s", self._db_path, exc_info=True)
            self._closed = True
        logger.debug("SQLiteJobQueue shutdown (db=%s)", self._db_path)
