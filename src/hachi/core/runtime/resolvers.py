"""Resolvers and restart-recovery helpers for durable runs (BB-369).

Keeps ``WaitKind.TIME`` sweeping, ``WaitKind.EVENT`` bus bridging, resume-cursor
computation, and crash-recovery logic in one focused module so
``src/hachi/gateway/orchestrator.py`` and ``src/hachi/cli/gateway_server.py``
share a single implementation.
"""

from __future__ import annotations

import contextlib
import datetime
import fnmatch
import logging
from typing import TYPE_CHECKING, Any

from hachi.core.events import now_iso
from hachi.core.runtime.state import RunState, RunStatus, WaitCondition, WaitKind
from hachi.jobs import Job, JobStatus

if TYPE_CHECKING:
    from hachi.core.events import EventBus, RuntimeEvent
    from hachi.core.runtime.store import RunStateStore
    from hachi.core.runtime.waits import WaitConditionRegistry
    from hachi.jobs.queue import JobQueue

logger = logging.getLogger(__name__)


def compute_resume_cursor(memory: object) -> int:
    """Return a positive turn index (>= 1) for a suspended run."""
    messages = getattr(memory, "messages", None)
    if not isinstance(messages, list):
        return 1
    user_turns = sum(1 for msg in messages if getattr(msg, "role", "") == "user")
    return max(1, user_turns)


def _parse_utc_iso(raw: str | None) -> datetime.datetime | None:
    """Parse an ISO-8601 timestamp string into a UTC-aware datetime, or None."""
    if not raw:
        return None
    try:
        dt = datetime.datetime.fromisoformat(raw)
    except ValueError:
        return None
    if dt.tzinfo is None:
        return dt.replace(tzinfo=datetime.UTC)
    return dt


def _due_wake_reason(
    wait: WaitCondition, now: datetime.datetime
) -> tuple[str, dict[str, Any]] | None:
    """Return ``(job_prefix, wake_result)`` when *wait* is due at *now*, else None."""
    if wait.kind == WaitKind.TIME:
        wake_dt = _parse_utc_iso(wait.key)
        if wake_dt is not None and now >= wake_dt:
            return (
                "time_wake",
                {
                    "reason": "time_reached",
                    "wait_kind": WaitKind.TIME.value,
                    "wait_key": wait.key,
                },
            )
    timeout_dt = _parse_utc_iso(wait.timeout_at)
    if timeout_dt is not None and now >= timeout_dt:
        return (
            "timeout_sweep",
            {
                "reason": "timeout",
                "wait_kind": wait.kind.value,
                "timeout_at": wait.timeout_at,
            },
        )
    return None


def _enqueue_wake_job(
    job_queue: JobQueue,
    run: RunState,
    prefix: str,
    result: dict[str, Any],
) -> None:
    """Enqueue a ``resume_run`` job for *run*."""
    job = Job(
        job_id="",
        name=f"{prefix}:{run.run_id[:8]}",
        handler_name="resume_run",
        payload={"run_id": run.run_id, "result": result},
        status=JobStatus.PENDING,
        session_id=run.session_id,
    )
    job_queue.enqueue(job)


def _claim_wait_for_sweep(
    registry: WaitConditionRegistry,
    run: RunState,
    result: dict[str, Any],
) -> bool:
    """Resolve or mark *run*'s wait key once so repeated sweeps never double-enqueue."""
    if run.wait is None:
        return False
    if registry.get_condition(run.run_id) is not None:
        return registry.resolve(run.wait.key, result) is not None
    if run.wait.key in registry._resolved:
        return False
    registry._resolved.add(run.wait.key)
    return True


def sweep_due_runs(
    job_queue: JobQueue,
    *,
    now: datetime.datetime | None = None,
    store: RunStateStore | None = None,
    wait_registry: WaitConditionRegistry | None = None,
) -> list[str]:
    """Sweep WAITING runs that are past their ``WaitKind.TIME`` key or ``timeout_at``."""
    from hachi.core.runtime.store import RunStateStore as _RunStateStore
    from hachi.core.runtime.waits import get_wait_registry

    current = now or datetime.datetime.now(datetime.UTC)
    registry = wait_registry or get_wait_registry()
    swept: list[str] = []

    try:
        with contextlib.ExitStack() as stack:
            if store is not None:
                active_store = store
            elif isinstance(_RunStateStore, type):
                active_store = stack.enter_context(contextlib.closing(_RunStateStore()))
            else:
                active_store = _RunStateStore()
            waiting_runs = active_store.waiting()

        for run in waiting_runs:
            due = _due_wake_reason(run.wait, current) if run.wait is not None else None
            if due is None:
                continue
            prefix, result = due
            if not _claim_wait_for_sweep(registry, run, result):
                continue
            try:
                _enqueue_wake_job(job_queue, run, prefix, result)
                swept.append(run.run_id)
                logger.info(
                    "sweep_due_runs: woke WAITING run %r (%s)",
                    run.run_id,
                    result["reason"],
                )
            except Exception:
                logger.warning(
                    "sweep_due_runs: failed to enqueue wake for run %r",
                    run.run_id,
                    exc_info=True,
                )
    except Exception:
        logger.debug("sweep_due_runs: store read failed", exc_info=True)

    return swept


class EventWaitBridge:
    """Bridge ``EventBus`` events to armed ``WaitKind.EVENT`` durable runs."""

    def __init__(
        self,
        event_bus: EventBus,
        wait_registry: WaitConditionRegistry,
        job_queue: JobQueue,
    ) -> None:
        self._bus = event_bus
        self._wait_registry = wait_registry
        self._job_queue = job_queue
        self._subscription: Any = None

    def start(self) -> None:
        """Subscribe to all events on the bus to match armed ``WaitKind.EVENT`` patterns."""
        if self._subscription is not None:
            return
        self._subscription = self._bus.subscribe(
            "*", self._on_event, mode="sync", name="durable_event_wait_bridge"
        )

    def stop(self) -> None:
        """Unsubscribe from the event bus."""
        if self._subscription is not None:
            self._bus.unsubscribe(self._subscription)
            self._subscription = None

    def _on_event(self, event: RuntimeEvent) -> None:
        """Resolve any armed ``WaitKind.EVENT`` pattern matching *event.name*."""
        for key, run_id in self._wait_registry.list_armed():
            cond = self._wait_registry.get_condition(run_id)
            if cond is None or cond.kind != WaitKind.EVENT:
                continue
            if not fnmatch.fnmatchcase(event.name, key):
                continue
            result: dict[str, Any] = {
                "reason": "event",
                "event_name": event.name,
                "payload": dict(event.payload),
            }
            resolved_run_id = self._wait_registry.resolve(key, result)
            if resolved_run_id is None:
                continue
            job = Job(
                job_id="",
                name=f"event_wake:{resolved_run_id[:8]}",
                handler_name="resume_run",
                payload={"run_id": resolved_run_id, "result": result},
                status=JobStatus.PENDING,
            )
            self._job_queue.enqueue(job)
            logger.info(
                "EventWaitBridge: event %r matched pattern %r -> enqueued resume for %r",
                event.name,
                key,
                resolved_run_id,
            )


def start_event_wait_bridge(
    event_bus: EventBus | None,
    wait_registry: WaitConditionRegistry,
    job_queue: JobQueue,
    shared: object | None = None,
) -> EventWaitBridge | None:
    """Start one process-wide ``EventWaitBridge`` when *event_bus* is active."""
    if event_bus is None:
        return None
    claim_fn = getattr(shared, "claim_background_task", None)
    if callable(claim_fn) and not claim_fn("event_wait_bridge"):
        return None
    bridge = EventWaitBridge(event_bus, wait_registry, job_queue)
    bridge.start()
    return bridge


def recover_durable_runs(
    store: RunStateStore,
    job_queue: JobQueue,
    wait_registry: WaitConditionRegistry,
) -> tuple[int, int, int]:
    """Re-arm WAITING runs and recover or fail crashed RUNNING runs.

    Returns:
        ``(rearmed_count, requeued_count, failed_count)``.
    """
    rearmed = 0
    requeued = 0
    failed = 0

    for run in store.waiting():
        try:
            if run.wait is not None:
                wait_registry.arm(run.run_id, run.wait)
                rearmed += 1
        except Exception:
            logger.warning(
                "recover_durable_runs: failed to re-arm run %r", run.run_id, exc_info=True
            )

    for run in store.list_all(limit=500):
        if run.status != RunStatus.RUNNING:
            continue
        try:
            if run.resume_cursor and run.resume_cursor > 0:
                requeued_run = store.requeue_crashed_running(run.run_id, now_iso())
                if requeued_run is None:
                    continue
                _enqueue_wake_job(
                    job_queue,
                    requeued_run,
                    "resume_run_recovery",
                    {"reason": "crash_recovery"},
                )
                requeued += 1
            else:
                failed_run = run.model_copy(
                    update={
                        "status": RunStatus.FAILED,
                        "payload": {
                            **run.payload,
                            "error": "Process crashed while RUNNING; no resume cursor",
                        },
                        "updated_at": now_iso(),
                    }
                )
                store.upsert(failed_run)
                failed += 1
        except Exception:
            logger.warning(
                "recover_durable_runs: failed to recover RUNNING run %r",
                run.run_id,
                exc_info=True,
            )

    return rearmed, requeued, failed
