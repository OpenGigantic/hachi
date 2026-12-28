"""Save a suspended task, and queue the jobs that carry it on."""

from __future__ import annotations

import fnmatch
import logging
import sqlite3
import uuid
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any

from hachi.core.config import SettingsFileError, load_effective_config
from hachi.core.events import RUN_SUSPENDED, now_iso
from hachi.core.runtime import store, waits
from hachi.core.runtime.resume import can_resume
from hachi.core.runtime.state import RunState, RunStatus, WaitCondition, WaitKind
from hachi.gateway._waiting_runs import run_so_far
from hachi.gateway.shared_services import ProcessSharedServices, open_run_state_store
from hachi.jobs import Job

if TYPE_CHECKING:
    from collections.abc import Callable

    from hachi.core.agent import SuspendWorkflow
    from hachi.core.config import ResolvedConfig
    from hachi.core.events import EventBus, RuntimeEvent
    from hachi.core.runtime.waits import WaitConditionRegistry
    from hachi.gateway.control_plane import GatewayControlPlane
    from hachi.gateway.orchestrator import AgentSession
    from hachi.jobs import JobQueue

logger = logging.getLogger(__name__)

_WAKE = "resume_run"


def save_wait(session: AgentSession, turn_id: str, wait: SuspendWorkflow) -> str:
    """Save the task that a turn suspended, so that a wake or its time can carry it on.

    Args:
        session: The session whose turn has just ended.
        turn_id: The turn.
        wait: What the task waits for.

    Returns:
        What to add to the turn's reply: when the task goes on by itself, or that it couldn't
        be saved. It is empty for a task that waits for something else than a time.
    """
    try:
        run = _build_run(session, turn_id, wait)
        with open_run_state_store() as runs:
            runs.upsert(run)
    except Exception as exc:  # A boundary: the turn has ended, and its reply says what failed.
        logger.warning("Could not save the task that turn %s suspended", turn_id, exc_info=True)
        return (
            f"\n\n[Hachi couldn't save this task: {exc}. "
            "It won't go on by itself, so ask again later.]"
        )
    _announce(session, turn_id, run)
    if run.wait is None or run.wait.kind is not WaitKind.TIME or session._job_queue is None:
        return ""
    try:
        session._job_queue.enqueue(timed_wake_job(run, run.wait.key))
    except Exception as exc:  # A boundary, as above. ``queue_missing_wakes`` repairs it.
        logger.warning("Could not queue the wake of run %s", run.run_id, exc_info=True)
        return (
            f"\n\n[Hachi couldn't plan this task for its time: {exc}. It goes on only after "
            "the next start of Hachi, so ask again if that is too late.]"
        )
    return f"\n\n[{_promise_wake(run.wait.key, run.session_id)}]"


def _promise_wake(time: str, session_id: str) -> str:
    """Say when a task goes on by itself, in the computer's time zone (BB-762)."""
    at = datetime.fromisoformat(time).astimezone()
    day = f"{at:%A}, {at.day} {at:%B %Y}"
    try:
        is_served = can_resume(session_id)
    except sqlite3.Error:  # The other sentence is true as well.
        is_served = False
    otherwise = (
        ", or after its next start if it isn't running then."
        if is_served
        else " if `hachi serve` is running then, or after its next start."
    )
    return f"Hachi goes on with this task by itself on {day}, at {at:%H:%M}{otherwise}"


def _build_run(session: AgentSession, turn_id: str, wait: SuspendWorkflow) -> RunState:
    """Return the saved form of a task that waits. An unknown wait is one for a person."""
    now, scheduled = now_iso(), run_so_far(session)
    kind = WaitKind(wait.wait_kind) if wait.wait_kind in set(WaitKind) else WaitKind.USER
    payload: dict[str, Any] = {"reason": wait.reason, "turn_id": turn_id}
    if scheduled:
        payload["scheduled"] = scheduled.model_dump(mode="json")
    return RunState(
        run_id=str(uuid.uuid4()),
        session_id=session._session_id or "",
        status=RunStatus.WAITING,
        wait=WaitCondition(kind=kind, key=wait.wait_key, created_at=now),
        payload=payload,
        updated_at=now,
    )


def _announce(session: AgentSession, turn_id: str, run: RunState) -> None:
    """Tell this process that a task waits. The task is saved, whether or not that works."""
    if run.wait is None:
        return
    event = {
        "run_id": run.run_id,
        "session_id": run.session_id,
        "turn_id": turn_id,
        "wait_kind": run.wait.kind.value,
        "wait_key": run.wait.key,
        "reason": run.payload["reason"],
    }
    try:
        waits.get_wait_registry().arm(run.run_id, run.wait)
        session._emit_event(RUN_SUSPENDED, event)
    except Exception:  # A boundary: a listener that fails must not take the reply away.
        logger.warning("Could not announce that run %s waits", run.run_id, exc_info=True)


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
    runs = store.RunStateStore()
    try:
        waiting = [run for run in runs.waiting() if run.turn_id and not run.detail]
    finally:
        runs.close()
    queued = {job.payload.get("run_id") for job in queue.find_unfinished(_WAKE)}
    for run in waiting:
        if run.wait and run.wait.kind is WaitKind.TIME and run.run_id not in queued:
            queue.enqueue(timed_wake_job(run, run.wait.key))


class EventWaitBridge:
    """Wake durable EVENT waits whose pattern matches an event on the EventBus."""

    def __init__(self, wait_registry: WaitConditionRegistry, job_queue: JobQueue) -> None:
        self._wait_registry = wait_registry
        self._job_queue = job_queue
        self._subscriptions: list[tuple[EventBus, Any]] = []

    def attach(self, event_bus: EventBus) -> None:
        """Subscribe to *event_bus* once so events from later sessions are heard too."""
        if any(bus is event_bus for bus, _subscription in self._subscriptions):
            return
        subscription = event_bus.subscribe(
            "*", self._on_event, mode="sync", name="durable_event_wait_bridge"
        )
        self._subscriptions.append((event_bus, subscription))

    def stop(self) -> None:
        """Unsubscribe from every attached event bus."""
        for event_bus, subscription in self._subscriptions:
            event_bus.unsubscribe(subscription)
        self._subscriptions.clear()

    def _matching_keys(self, event_name: str) -> list[str]:
        """Return armed EVENT wait keys whose pattern matches *event_name*."""
        keys: list[str] = []
        for key, run_id in self._wait_registry.list_armed():
            if key in keys:
                continue
            condition = self._wait_registry.get_condition(run_id)
            if condition is None or condition.kind is not WaitKind.EVENT:
                continue
            if fnmatch.fnmatchcase(event_name, key):
                keys.append(key)
        return keys

    def _on_event(self, event: RuntimeEvent) -> None:
        """Resolve matching EVENT waits and enqueue one wake job for every run."""
        keys = self._matching_keys(event.name)
        if not keys:
            return
        result: dict[str, Any] = {
            "reason": "event",
            "event_name": event.name,
            "payload": dict(event.payload),
        }
        run_ids: list[str] = []
        for key in keys:
            run_ids.extend(self._wait_registry.resolve_all(key, result))
        if not run_ids:
            return
        with open_run_state_store() as runs:
            for run_id in run_ids:
                run = runs.get(run_id)
                if run is None:
                    logger.warning(
                        "EventWaitBridge: run %r is missing; skipping event %r",
                        run_id,
                        event.name,
                    )
                    continue
                job = wake_job(run, result)
                self._job_queue.enqueue(job)
                logger.info("EventWaitBridge: event %r woke run %r", event.name, run_id)


def start_event_wait_bridge(
    event_bus: EventBus | None,
    wait_registry: WaitConditionRegistry,
    job_queue: JobQueue,
    shared: ProcessSharedServices | None = None,
) -> EventWaitBridge | None:
    """Attach the process EventWaitBridge to *event_bus* when a bus is active.

    Args:
        event_bus: The session's event bus, or None when the bus is off.
        wait_registry: The process wait registry.
        job_queue: The queue that carries the wake jobs.
        shared: The process shared services that hold the one bridge.

    Returns:
        The process bridge, or None when no event bus is active.
    """
    if event_bus is None:
        return None
    bridge: EventWaitBridge | None = shared.event_wait_bridge if shared is not None else None
    if bridge is None:
        bridge = EventWaitBridge(wait_registry, job_queue)
        if shared is not None:
            shared.event_wait_bridge = bridge
    bridge.attach(event_bus)
    return bridge


def _boot_gateway_durable_runs(
    control_plane: GatewayControlPlane,
    config_loader: Callable[[], ResolvedConfig] | None = None,
) -> None:
    """Start the event wait bridge at gateway boot when durable handlers are enabled.

    Args:
        control_plane: The gateway control plane that supplies the wake queue.
        config_loader: Optional config reader, used by tests.
    """
    loader = config_loader or load_effective_config
    try:
        config = loader()
    except SettingsFileError:
        return
    if not config.jobs.durable_handlers:
        return
    queue = control_plane.resolve_wake_queue()
    if queue is None:
        return
    wait_registry = waits.get_wait_registry()
    shared = ProcessSharedServices.instance()
    if shared is not None:
        shared.wait_registry = wait_registry
    start_event_wait_bridge(
        shared.event_bus if shared is not None else None,
        wait_registry,
        queue,
        shared=shared,
    )
