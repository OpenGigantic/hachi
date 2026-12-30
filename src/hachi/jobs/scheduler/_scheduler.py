"""The scheduler that fires due schedules, and the thread that ticks it."""

from __future__ import annotations

import logging
import operator
import queue
import threading
import uuid
from contextlib import contextmanager, suppress
from dataclasses import fields
from datetime import datetime, timedelta
from typing import TYPE_CHECKING

from hachi.jobs.scheduler._cron import _parse_cron, cron_next
from hachi.jobs.scheduler._delivery import check_delivery
from hachi.jobs.scheduler._runs import RunNotStartedError, RunOutcome, RunResult
from hachi.jobs.scheduler._schedule import Schedule, ScheduleKind, _now, _parse_dt

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator

    from hachi.jobs.scheduler._runs import ScheduleRun
    from hachi.jobs.scheduler._store import ScheduleStore

    Fire = Callable[[Schedule], RunResult | None]

logger = logging.getLogger(__name__)

_COMPLETED = RunResult()

# A retried create_schedule (LLM retry, tool-pool re-dispatch, turn resume) with the same
# logical identity inside this window returns the EXISTING schedule instead of minting a
# duplicate recurring job, so a retry never repeats the side effect. The window is short:
# long enough to absorb retry storms, short enough that an intentional re-creation much
# later is still honored.
_DEDUP_WINDOW_SECONDS = 60.0

# The fields that make two schedules the same request: they differ if any of these do.
_identity = operator.attrgetter(
    "name",
    "task",
    "kind",
    "run_at",
    "interval_seconds",
    "cron",
    "timezone",
    "deliver_to",
    "webhook_url",
    "condition_skill",
)


def _log_missed_runs(schedule: Schedule, now: datetime) -> None:
    """Log how many interval or cron occurrences a late fire collapses into one."""
    if not schedule.next_run or schedule.kind not in (ScheduleKind.INTERVAL, ScheduleKind.CRON):
        return
    scheduled_at = _parse_dt(schedule.next_run)
    if schedule.kind == ScheduleKind.INTERVAL and schedule.interval_seconds:
        elapsed = max(0.0, (now - scheduled_at).total_seconds())
        missed = int(elapsed // schedule.interval_seconds)
        if missed > 0:
            logger.info(
                "Schedule %s (%s): collapsed %d missed interval occurrence(s) into one "
                "catch-up run (interval=%ds, overdue by %.1fs).",
                schedule.schedule_id,
                schedule.name,
                missed,
                schedule.interval_seconds,
                elapsed,
            )
    elif schedule.kind == ScheduleKind.CRON and schedule.cron:
        # Count missed cron occurrences by walking forward from scheduled_at.
        missed = 0
        try:
            probe = scheduled_at
            while True:
                nxt_probe = cron_next(schedule.cron, probe, tz_name=schedule.timezone)
                if nxt_probe > now:
                    break
                missed += 1
                probe = nxt_probe
                if missed >= 1440:  # safety: don't iterate forever
                    break
        except Exception:  # noqa: BLE001 - the count is only logged; it must not stop the advance
            logger.debug(
                "Could not count missed runs of schedule %s", schedule.schedule_id, exc_info=True
            )
        if missed > 0:
            logger.info(
                "Schedule %s (%s): collapsed %d missed cron occurrence(s) into one "
                "catch-up run (expr=%r).",
                schedule.schedule_id,
                schedule.name,
                missed,
                schedule.cron,
            )


def _advance(schedule: Schedule, now: datetime) -> None:
    """Count a run that started at *now*, and set when the next one is due, if any."""
    schedule.last_run = now.isoformat()
    schedule.run_count += 1
    if schedule.kind == ScheduleKind.ONCE:
        schedule.enabled = False
        schedule.next_run = None
    else:
        nxt = schedule.compute_next(after=now)
        schedule.next_run = nxt.isoformat() if nxt else None


def _update(known: Schedule | None, saved: Schedule) -> Schedule:
    """Return *known* with the values of *saved*, so that its holders see them too."""
    if known is None:
        return saved
    for item in fields(Schedule):
        setattr(known, item.name, getattr(saved, item.name))
    return known


class Scheduler:
    """Manage recurring schedules over an injected clock.

    All time-dependent methods accept an explicit ``now`` (defaulting to the real
    UTC clock) so behavior is deterministic and unit-testable.

    The file is the only truth
    --------------------------
    The gateway, the terminal UI, and ``hachi schedule`` can all have a scheduler over the
    same file. Each method reads the file again under its lock before it answers or
    changes something (BB-408).

    Claimed runs
    ------------
    A run is claimed in the file before it starts, so no other process starts it too. A
    run whose process died is recorded as interrupted and isn't repeated, because it may
    have sent something already (BB-409). A recurring schedule goes on with its next time.

    Missed-run semantics
    --------------------
    When :meth:`tick` wakes and a schedule is overdue by N occurrences, **exactly
    one catch-up run fires** (the ``collapse-to-one`` strategy).  The N-1 skipped
    occurrences are logged at INFO level.  This is intentional: a burst of catch-up
    work from a long-sleeping daemon would likely hammer downstream systems and confuse
    users.  Callers that need different semantics (e.g. replay every missed occurrence)
    should call :meth:`due` and :meth:`mark_fired` directly.

    Tick serialization guarantee
    ----------------------------
    :meth:`tick` processes due schedules **sequentially** (one-at-a-time) inside the
    caller's thread.  A slow ``fire`` callback delays subsequent schedules within the
    *same* tick but the ``ScheduleRunner`` loop measures time from tick completion, so
    the *next* tick is not shortened.
    """

    def __init__(self, store: ScheduleStore) -> None:
        self._store = store
        self._runs = store.runs
        self._lock = threading.RLock()
        self._schedules: dict[str, Schedule] = {s.schedule_id: s for s in store.load()}

    # ---- queries ----

    def list_schedules(self) -> list[Schedule]:
        return list(self._current().values())

    def get(self, schedule_id: str) -> Schedule | None:
        """Return a schedule by exact id, or by unique prefix."""
        schedules = self._current()
        if schedule_id in schedules:
            return schedules[schedule_id]
        matches = [s for sid, s in schedules.items() if sid.startswith(schedule_id)]
        return matches[0] if len(matches) == 1 else None

    def due(self, now: datetime | None = None) -> list[Schedule]:
        """Return the schedules whose time has come, without those that are running."""
        now = now or _now()
        schedules = self._current().values()
        return [s for s in schedules if s.is_due(now) and not self.is_running(s.schedule_id)]

    def runs(self, schedule_id: str) -> list[ScheduleRun]:
        """Return the last runs of a schedule, newest first."""
        self._current()
        return self._runs.of(schedule_id)

    def is_running(self, schedule_id: str) -> bool:
        """Return whether a run of the schedule goes on, as of the last look at the file."""
        return self._runs.is_running(schedule_id)

    # ---- mutations ----

    def add(  # noqa: PLR0913 - one keyword per schedule field, which callers pass by name
        self,
        *,
        name: str,
        task: str,
        kind: ScheduleKind | str,
        run_at: str | None = None,
        interval_seconds: int | None = None,
        cron: str | None = None,
        timezone: str = "utc",
        deliver_to: str = "chat",
        webhook_url: str | None = None,
        condition_skill: str | None = None,
        now: datetime | None = None,
        dedup_window_seconds: float = _DEDUP_WINDOW_SECONDS,
    ) -> Schedule:
        now = now or _now()
        kind = ScheduleKind(kind)
        self._validate(kind, run_at, interval_seconds, cron)
        check_delivery(deliver_to, webhook_url)
        schedule = Schedule(
            schedule_id=str(uuid.uuid4()),
            name=name,
            task=task,
            kind=kind,
            run_at=run_at,
            interval_seconds=interval_seconds,
            cron=cron,
            timezone=timezone,
            deliver_to=deliver_to.lower(),
            webhook_url=webhook_url,
            condition_skill=condition_skill,
            created_at=now.isoformat(),
        )
        with self._transaction():
            # Idempotency: a retried create with the same logical identity inside
            # the dedup window returns the existing schedule rather than a duplicate. Scanning
            # the live store keeps the dedup record and the source of truth in sync (no parallel
            # bookkeeping that could drift from what is actually scheduled).
            duplicate = self._find_recent_duplicate(
                schedule, now=now, window_seconds=dedup_window_seconds
            )
            if duplicate is not None:
                return duplicate
            nxt = schedule.compute_next(after=now - timedelta(seconds=1))
            schedule.next_run = nxt.isoformat() if nxt else None
            self._schedules[schedule.schedule_id] = schedule
            self._persist()
            return schedule

    def _find_recent_duplicate(
        self, candidate: Schedule, *, now: datetime, window_seconds: float
    ) -> Schedule | None:
        """Return a schedule with the same identity created in the last window, or None.

        The window is the ``window_seconds`` before ``now``.

        Suppresses duplicate creations from a retried ``create_schedule``. A
        non-positive window disables dedup. Identity is the full set of user-meaningful
        fields: two schedules that differ in *any* of them are distinct.
        """
        if window_seconds <= 0:
            return None
        identity = _identity(candidate)
        for s in self._schedules.values():
            if _identity(s) == identity and s.created_at:
                age = abs((now - _parse_dt(s.created_at)).total_seconds())
                if age <= window_seconds:
                    return s
        return None

    def cancel(self, schedule_id: str) -> bool:
        with self._transaction():
            if schedule_id not in self._schedules:
                return False
            del self._schedules[schedule_id]
            self._persist()
            self._runs.keep_only(self._schedules)
            return True

    def set_enabled(self, schedule_id: str, *, enabled: bool) -> bool:
        with self._transaction():
            s = self._schedules.get(schedule_id)
            if not s:
                return False
            s.enabled = enabled
            self._persist()
            return True

    def claim(
        self, schedule_id: str, now: datetime | None = None, *, only_if_due: bool = False
    ) -> bool:
        """Claim the next run of a schedule for this process, and return whether it may start.

        End a claimed run with :meth:`mark_fired` or :meth:`release`.

        Args:
            schedule_id: The exact id of the schedule.
            now: When the run starts.
            only_if_due: Refuse the claim if another process has just done the due run.

        Returns:
            False if a run of the schedule goes on in any process, or there is no such
            schedule.
        """
        now = now or _now()
        with self._transaction():
            schedule = self._schedules.get(schedule_id)
            if schedule is None or self.is_running(schedule_id):
                return False
            if only_if_due and not schedule.is_due(now):
                return False
            self._runs.start(schedule_id, now)
            return True

    def mark_fired(self, schedule: Schedule, now: datetime, result: RunResult = _COMPLETED) -> None:
        """Record a fire and how it ended, and advance (or retire) the schedule.

        Missed-run logging: if the schedule's ``next_run`` was long in the past,
        we log how many occurrences were implicitly skipped so operators can see
        that the scheduler is collapsing missed runs rather than silently losing them.

        Args:
            schedule: The schedule, which may have been removed during the run.
            now: When the run started.
            result: How the run ended.
        """
        with self._transaction():
            current = self._schedules.get(schedule.schedule_id)
            if current is not None:
                _log_missed_runs(current, now)
                _advance(current, now)
                self._persist()
            self._runs.finish(schedule.schedule_id, result)

    def release(self, schedule: Schedule, error: Exception) -> None:
        """End a claimed run that raised, and leave the schedule as due as it was.

        Args:
            schedule: The schedule.
            error: What the run raised. It is recorded, unless it says that the run
                never began.
        """
        with self._transaction():
            if isinstance(error, RunNotStartedError):
                self._runs.drop(schedule.schedule_id)
            else:
                reason = str(error) or type(error).__name__
                self._runs.finish(schedule.schedule_id, RunResult(RunOutcome.FAILED, reason))

    def tick(
        self,
        fire: Fire,
        now: datetime | None = None,
        *,
        condition_evaluator: Callable[[str], bool] | None = None,
    ) -> list[Schedule]:
        """Fire every due schedule via ``fire`` and advance each. Returns those fired.

        Semantics
        ---------
        - A ``fire`` callback that raises does **not** advance the schedule (so it
          stays due and is retried on the next tick); other schedules are unaffected.
        - Schedules are processed **one at a time** (no concurrent dispatch).  A slow
          ``fire`` callback will delay others in the same tick but will not suppress
          them; all due schedules within a single :meth:`tick` call are eventually
          processed.
        - A schedule that another process runs, or has just run, is skipped.
        - If a schedule becomes overdue by multiple occurrences between ticks, only
          **one** catch-up run fires (see class docstring for rationale).

        Args:
            fire:                Callback invoked for each due schedule. It returns how the
                                 run ended, or None if it completed.
            now:                 Override the current time (for testing).
            condition_evaluator: Optional callable that takes a skill name and returns
                                 ``True`` if the condition passes.  If a schedule has
                                 a ``condition_skill`` and the evaluator returns ``False``,
                                 the schedule is skipped (not advanced) for this tick.

        Returns:
            List of schedules that were fired and advanced.
        """
        now = now or _now()
        fired: list[Schedule] = []
        for schedule in self.due(now):
            # Evaluate optional condition before firing.
            if schedule.condition_skill and condition_evaluator is not None:
                try:
                    if not condition_evaluator(schedule.condition_skill):
                        logger.debug(
                            "Schedule %s condition '%s' not met; skipping",
                            schedule.schedule_id,
                            schedule.condition_skill,
                        )
                        continue
                except Exception as cond_err:  # noqa: BLE001 - a failing condition skips this tick
                    logger.warning(
                        "Schedule %s condition evaluation failed: %s",
                        schedule.schedule_id,
                        cond_err,
                        exc_info=True,
                    )
                    continue
            if not self.claim(schedule.schedule_id, now, only_if_due=True):
                continue
            try:
                result = fire(schedule)
            except RunNotStartedError as e:
                self.release(schedule, e)
                continue
            except Exception as e:  # a boundary: a failed fire stays due, and the rest still run
                logger.error(
                    "Schedule %s (%s) fire failed: %s",
                    schedule.schedule_id,
                    schedule.name,
                    e,
                    exc_info=True,
                )
                self.release(schedule, e)
                continue
            self.mark_fired(schedule, now, result or _COMPLETED)
            fired.append(schedule)
        return fired

    def run_now(
        self,
        schedule_id: str,
        fire: Fire,
        now: datetime | None = None,
    ) -> bool:
        """Force-fire one schedule immediately, regardless of its ``next_run``.

        Mirrors the per-schedule body of :meth:`tick` (same ``fire`` +
        :meth:`mark_fired` sequencing) but bypasses the ``due()`` gate and the
        condition-skill evaluator. This is an explicit user-triggered run, not
        an automatic tick, so it always executes unless a run goes on already.

        A ``fire`` callback that raises does **not** advance the schedule (same
        semantics as :meth:`tick`) and the exception propagates to the caller so
        a manual "run now" surfaces failures instead of silently swallowing them.

        Args:
            schedule_id: Exact id or unique prefix (see :meth:`get`).
            fire:        Callback invoked with the resolved :class:`Schedule`. It returns
                         how the run ended, or None if it completed.
            now:         Override the current time (for testing).

        Returns:
            ``True`` if the schedule was found and fired; ``False`` if no
            schedule matches ``schedule_id``, or a run of it goes on in any process.
        """
        now = now or _now()
        schedule = self.get(schedule_id)
        if schedule is None or not self.claim(schedule.schedule_id, now):
            return False
        try:
            result = fire(schedule)
        except Exception as e:
            self.release(schedule, e)
            raise
        self.mark_fired(schedule, now, result or _COMPLETED)
        return True

    # ---- internals ----

    @staticmethod
    def _validate(
        kind: ScheduleKind,
        run_at: str | None,
        interval_seconds: int | None,
        cron: str | None,
    ) -> None:
        if kind == ScheduleKind.ONCE:
            if not run_at:
                raise ValueError("kind 'once' requires run_at (ISO datetime)")
            _parse_dt(run_at)
        elif kind == ScheduleKind.INTERVAL:
            if not interval_seconds or interval_seconds <= 0:
                raise ValueError("kind 'interval' requires a positive interval_seconds")
        elif kind == ScheduleKind.CRON:
            if not cron:
                raise ValueError("kind 'cron' requires a cron expression")
            _parse_cron(cron)  # raises on malformed expressions

    @contextmanager
    def _transaction(self) -> Iterator[None]:
        """Hold the lock of the file, with what is in it now in memory. It doesn't nest."""
        with self._lock, self._store.locked():
            self._refresh()
            yield

    def _current(self) -> dict[str, Schedule]:
        """Return the schedules in the file, or the last known ones if it can't be opened."""
        try:
            with self._transaction():
                return self._schedules
        except OSError as e:
            logger.warning("Could not read the schedules again: %s", e)
            return self._schedules

    def _refresh(self) -> None:
        saved = self._store.read()
        if saved is None:
            self._persist()  # The damaged file was moved aside, so this replaces nothing.
        else:
            known = self._schedules
            self._schedules = {s.schedule_id: _update(known.get(s.schedule_id), s) for s in saved}
        self._runs.refresh()
        for run in self._runs.lost():
            self._interrupt(run)

    def _interrupt(self, run: ScheduleRun) -> None:
        """Record that a crash ended *run*, and advance the schedule if the run was due."""
        logger.warning(
            "Schedule %s: the run that started at %s was interrupted and isn't repeated",
            run.schedule_id,
            run.started_at,
        )
        schedule = self._schedules.get(run.schedule_id)
        started_at = _parse_dt(run.started_at)
        if schedule is not None and schedule.is_due(started_at):
            _advance(schedule, started_at)
            self._persist()
        self._runs.mark_lost(run)

    def _persist(self) -> None:
        """Write the schedules. Only inside :meth:`_transaction`."""
        self._store.write(list(self._schedules.values()))


class ScheduleRunner:
    """Background thread that calls ``scheduler.tick()`` on a fixed interval.

    Its owner starts it once and stops it on shutdown. The tick interval
    defaults to 30 s so sub-minute interval schedules fire on time without
    hammering the agent.

    The runner measures wall-clock time from the **end** of each tick so a slow
    ``fire`` callback never causes the *next* tick to run immediately after the
    previous one finishes. The full ``tick_interval_seconds`` gap is always
    honored between tick completions, unless :meth:`request` asks for a run.
    """

    def __init__(
        self,
        scheduler: Scheduler,
        fire: Fire,
        tick_interval_seconds: int = 30,
    ) -> None:
        self._scheduler = scheduler
        self._fire = fire
        self._interval = tick_interval_seconds
        self._stop = threading.Event()
        self._wake = threading.Event()
        self._requested: queue.SimpleQueue[str] = queue.SimpleQueue()
        self._thread = threading.Thread(target=self._loop, daemon=True, name="schedule-runner")

    @property
    def is_running(self) -> bool:
        """Whether the runner's thread has started and not ended yet."""
        return self._thread.is_alive()

    def start(self) -> None:
        self._thread.start()

    def request(self, schedule_id: str) -> None:
        """Run a schedule on the runner's thread as soon as it is free, due or not."""
        self._requested.put(schedule_id)
        self._wake.set()

    def stop(self, timeout: float = 2.0) -> None:
        """Signal the runner to exit and join its thread."""
        self._stop.set()
        self._wake.set()
        # BB-119: a runner that was never started has no thread to join;
        # joining it raises RuntimeError and aborts AgentSession.shutdown.
        if self._thread.ident is not None:
            self._thread.join(timeout=timeout)

    def _loop(self) -> None:
        while not self._stop.is_set():
            self._wake.wait(self._interval)
            self._wake.clear()
            if self._stop.is_set():
                return
            try:
                self._run_requested()
                self._scheduler.tick(self._fire)
            except Exception:
                logger.exception("ScheduleRunner tick error")

    def _run_requested(self) -> None:
        while not self._requested.empty():
            with suppress(RunNotStartedError):
                self._scheduler.run_now(self._requested.get(), self._fire)
