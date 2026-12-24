"""Run the schedules for as long as Hachi runs, whether or not a chat is open.

The gateway has one service, which starts and stops with it. No chat owns it, so closing a
chat or saving a setting doesn't stop the schedules (BB-406).
"""

from __future__ import annotations

import logging
import threading
import time
from contextlib import contextmanager
from typing import TYPE_CHECKING, Any

from hachi.core.config import get_hachi_paths
from hachi.core.errors import HachiError
from hachi.core.events import RuntimeEvent, RuntimeReadModelStore, now_iso
from hachi.gateway._waiting_runs import restore_run, save_run_so_far
from hachi.gateway.schedule_runs import (
    SCHEDULE_SURFACE,
    announced_run,
    boot_for_run,
    conversation_of,
    send_task,
)
from hachi.gateway.shared_services import ProcessSharedServices
from hachi.jobs.queue import report_start
from hachi.jobs.scheduler import (
    RunNotStartedError,
    Scheduler,
    ScheduleRunner,
    ScheduleStore,
    deliver_result,
)

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator

    from hachi.core.events import JobFailureSnapshot, JobSnapshot
    from hachi.core.runtime.state import ScheduledRun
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
        on_end: Callable[[AgentSession, str], None] | None = None,
        settings_number: Callable[[], int] = lambda: 0,
    ) -> None:
        """Create the service. It reads no file and starts no thread until it is used.

        Args:
            boot: ``boot_agent``, which starts the agent of each run.
            on_event: Receives the events of the runs and of their agents.
            on_end: Receives the agent of each run, after it has shut down, and the gateway id
                of the conversation.
            settings_number: Returns another number after each change of the settings.
        """
        self._boot = boot
        self._on_event = on_event
        self._on_end = on_end
        self._settings_number = settings_number
        self._one_at_a_time = threading.Lock()  # Held by the run in progress.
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

    def continue_run(self, run: ScheduledRun, prompt: str) -> str | None:
        """Carry on a run that waited, in an agent that ends with it, like any other run.

        Args:
            run: The run, with its turns so far.
            prompt: What it waited for.

        Returns:
            The reply, or None if the agent couldn't start.

        Raises:
            RunNotStartedError: If another run is in progress, or Hachi is stopping.
            HachiError: If the run can't go on at all. The message says why.
        """
        schedule = self._scheduler.get(run.schedule_id)
        if schedule is None:
            raise HachiError("Its schedule was deleted, so the task doesn't go on.")
        is_free = not self._scheduler.is_running(schedule.schedule_id)  # In any process.
        if not is_free or not self._one_at_a_time.acquire(blocking=False):
            raise RunNotStartedError("Another scheduled run is in progress")
        try:
            agent = self._boot_agent(schedule)
        except Exception:  # A boundary: an agent can fail to start in any way.
            logger.warning("The agent of a run that waited didn't start", exc_info=True)
            self._one_at_a_time.release()
            return None
        try:
            with self._in_progress(schedule, agent):
                report_start()
                restore_run(agent, run)
                try:
                    reply = agent.chat(prompt, surface=SCHEDULE_SURFACE)
                finally:
                    save_run_so_far(agent)
                deliver_result(schedule, reply)
            return reply
        finally:
            self._one_at_a_time.release()

    def stop_turn(self, session_id: str, *, for_good: bool = False) -> bool:
        """Stop the run in progress if it belongs to a conversation.

        Args:
            session_id: The conversation, by its gateway id or its saved id.
            for_good: Whether the agent may start no further turn either.

        Returns:
            Whether there was such a run.
        """
        with self._lock:
            running = self._running
        if running is None or session_id not in _ids(*running):
            return False
        if for_good:
            running[1].end_turns()
        else:
            running[1].loop.cancel()
        return True

    def active_jobs(self) -> tuple[JobSnapshot, ...]:
        """Return the run in progress, and the job of the gateway's own worker."""
        return self._jobs.active_jobs()

    def failed_jobs(self, limit: int) -> tuple[JobFailureSnapshot, ...]:
        """Return the last runs, and jobs of the gateway's own worker, that didn't complete."""
        return self._jobs.failed_jobs(limit=limit)

    def note_job(self, name: str, payload: dict[str, Any]) -> None:
        """List a job of the gateway's own worker with the runs, because no chat lists it.

        Args:
            name: The event of the job, such as ``job.started``.
            payload: What the event says.
        """
        self._jobs.append_event(RuntimeEvent(name=name, payload=payload, timestamp=now_iso()))

    def _emit(self, name: str, payload: dict[str, Any]) -> None:
        self.note_job(name, payload)
        if self._on_event is not None:
            self._on_event(name, payload)

    def _fire(self, schedule: Schedule) -> RunResult:
        with self._one_at_a_time:  # A run that waited can go on now.
            if self._stopping.is_set():
                raise RunNotStartedError("Hachi is stopping")
            return announced_run(schedule, self._emit, lambda: self._run(schedule))

    def _run(self, schedule: Schedule) -> RunResult:
        agent = self._boot_agent(schedule)
        with self._in_progress(schedule, agent):
            return send_task(agent, schedule)

    @contextmanager
    def _in_progress(self, schedule: Schedule, agent: AgentSession) -> Iterator[None]:
        """Let others stop a run while it is in progress, and end its agent with it."""
        with self._lock:
            self._running = (schedule.schedule_id, agent)
        try:
            if self._stopping.is_set():
                raise RunNotStartedError("Hachi is stopping")
            if self._scheduler.get(schedule.schedule_id) is None:
                raise RunNotStartedError("The schedule was deleted")
            yield
        finally:
            with self._lock:
                self._running = None
            _shut_down(agent)
            if self._on_end is not None:
                self._on_end(agent, conversation_of(schedule.schedule_id))

    def _boot_agent(self, schedule: Schedule) -> AgentSession:
        """Start the run's agent, and leave the event bus of the open chats in place.

        If a setting is saved meanwhile, the agent can have the old one, such as a wider tier.
        Then another agent starts in its place (BB-734).
        """
        before = ProcessSharedServices.instance()
        event_bus = before.event_bus if before is not None else None
        try:
            settings = self._settings_number()  # Before the agent reads them.
            agent = boot_for_run(schedule, self._boot, self._on_event)
            while (saved := self._settings_number()) != settings:
                _shut_down(agent)
                settings = saved
                agent = boot_for_run(schedule, self._boot, self._on_event)
        finally:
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


def _shut_down(agent: AgentSession) -> None:
    try:
        agent.shutdown()
    except Exception:  # A boundary: the run is over, and its result still counts.
        logger.warning("Could not shut down a scheduled run's agent", exc_info=True)


def _ids(schedule_id: str, agent: AgentSession) -> tuple[str, str | None]:
    """Return the ids of the conversation that a run is saved in."""
    return conversation_of(schedule_id), agent._session_id
