"""Run the schedules for as long as Hachi runs, whether or not a chat is open.

The gateway has one service, which starts and stops with it. No chat owns it, so closing a
chat or saving a setting doesn't stop the schedules (BB-406).
"""

from __future__ import annotations

import logging
import threading
import time
from typing import TYPE_CHECKING, Any

from hachi.core.config import get_hachi_paths
from hachi.core.events import RuntimeEvent, RuntimeReadModelStore, now_iso
from hachi.gateway.schedule_runs import announced_run, boot_for_run, send_task
from hachi.gateway.shared_services import ProcessSharedServices
from hachi.jobs.scheduler import RunNotStartedError, Scheduler, ScheduleRunner, ScheduleStore

if TYPE_CHECKING:
    from collections.abc import Callable

    from hachi.core.events import JobFailureSnapshot, JobSnapshot
    from hachi.gateway.orchestrator import AgentSession
    from hachi.jobs.scheduler import RunResult, Schedule

logger = logging.getLogger(__name__)

_STOP_SECONDS = 10.0


class ScheduleService:
    """The schedules of one Hachi process, and the thread that runs them."""

    def __init__(
        self,
        boot: Callable[..., AgentSession],
        on_event: Callable[[str, dict[str, Any]], None] | None = None,
    ) -> None:
        """Create the service. It reads no file and starts no thread until it is used.

        Args:
            boot: ``boot_agent``, which starts the agent of each run.
            on_event: Receives the events of the runs and of their agents.
        """
        self._boot = boot
        self._on_event = on_event
        self._jobs = RuntimeReadModelStore()
        self._lock = threading.Lock()
        self._stopping = threading.Event()
        self._stopping_since = 0.0
        self._opened: Scheduler | None = None
        self._runner: ScheduleRunner | None = None
        self._running: tuple[str, AgentSession] | None = None

    @property
    def _scheduler(self) -> Scheduler:
        with self._lock:
            if self._opened is None:
                self._opened = Scheduler(ScheduleStore(get_hachi_paths().schedules_file))
            return self._opened

    def start(self) -> None:
        """Start to run what is due, unless that has started or was stopped."""
        self._start()

    def _start(self) -> ScheduleRunner | None:
        scheduler = self._scheduler
        with self._lock:
            if self._runner is None and not self._stopping.is_set():
                self._runner = ScheduleRunner(scheduler, self._fire)
                self._runner.start()
            return self._runner

    def request_stop(self) -> None:
        """Start no further run, and tell the one in progress to end, without waiting."""
        if not self._stopping.is_set():
            self._stopping_since = time.monotonic()
            self._stopping.set()
        with self._lock:
            running = self._running
        if running is not None:
            running[1].end_turns()

    def stop(self) -> None:
        """End the run in progress, which is recorded as interrupted, and the thread."""
        self.request_stop()
        with self._lock:
            runner = self._runner
        if runner is None:
            return
        left = self._stopping_since + _STOP_SECONDS - time.monotonic()
        runner.stop(timeout=max(0.0, left))
        if runner.is_running:
            logger.warning("A scheduled run didn't end within %g seconds", _STOP_SECONDS)

    def list_schedules(self) -> list[dict[str, Any]]:
        """Return every schedule with its last runs, newest first."""
        return [
            {
                **schedule.to_dict(),
                "runs": [
                    run.model_dump(mode="json", exclude={"slot"})
                    for run in self._scheduler.runs(schedule.schedule_id)
                ],
            }
            for schedule in self._scheduler.list_schedules()
        ]

    def cancel(self, schedule_id: str) -> bool:
        """Remove a schedule, stop its run in progress, and return whether it existed."""
        was_removed = self._scheduler.cancel(schedule_id)
        if was_removed:
            self._cancel_run(schedule_id)
        return was_removed

    def set_enabled(self, schedule_id: str, *, enabled: bool) -> bool:
        """Turn a schedule on or off, and return whether it exists."""
        return self._scheduler.set_enabled(schedule_id, enabled=enabled)

    def run_now(self, schedule_id: str) -> str | None:
        """Run a schedule as soon as no other one runs, and return why that isn't possible."""
        schedule = self._scheduler.get(schedule_id)
        if schedule is None:
            return "There is no such schedule."
        if self._scheduler.is_running(schedule.schedule_id):
            return "This schedule is running already."
        runner = self._start()
        if runner is None or self._stopping.is_set():
            return "Hachi is stopping."
        runner.request(schedule.schedule_id)
        return None

    def active_jobs(self) -> tuple[JobSnapshot, ...]:
        """Return the run in progress, if there is one."""
        return self._jobs.active_jobs()

    def failed_jobs(self, limit: int) -> tuple[JobFailureSnapshot, ...]:
        """Return the last runs that didn't complete."""
        return self._jobs.failed_jobs(limit=limit)

    def _emit(self, name: str, payload: dict[str, Any]) -> None:
        self._jobs.append_event(RuntimeEvent(name=name, payload=payload, timestamp=now_iso()))
        if self._on_event is not None:
            self._on_event(name, payload)

    def _fire(self, schedule: Schedule) -> RunResult:
        if self._stopping.is_set():
            raise RunNotStartedError("Hachi is stopping")
        return announced_run(schedule, self._emit, lambda: self._run(schedule))

    def _run(self, schedule: Schedule) -> RunResult:
        agent = self._boot_agent(schedule)
        with self._lock:
            self._running = (schedule.schedule_id, agent)
        try:
            if self._stopping.is_set():
                raise RunNotStartedError("Hachi is stopping")
            return send_task(agent, schedule)
        finally:
            with self._lock:
                self._running = None
            try:
                agent.shutdown()
            except Exception:  # A boundary: the run is over, and its result still counts.
                logger.warning("Could not shut down a scheduled run's agent", exc_info=True)

    def _boot_agent(self, schedule: Schedule) -> AgentSession:
        """Start the run's agent, and leave the event bus of the open chats in place."""
        before = ProcessSharedServices.instance()
        event_bus = before.event_bus if before is not None else None
        agent = boot_for_run(schedule, self._boot, self._on_event)
        shared = ProcessSharedServices.instance()
        if shared is not None:
            shared.event_bus = event_bus
        return agent

    def _cancel_run(self, schedule_id: str) -> None:
        """Stop the turn in progress, if it belongs to *schedule_id*."""
        with self._lock:
            running = self._running
        if running is not None and schedule_id == running[0]:
            running[1].loop.cancel()
