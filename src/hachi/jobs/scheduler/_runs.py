"""The runs of every schedule: which ones go on, and how the others ended.

They are in a file next to the schedules, and the schedules' lock covers both files. A run
that goes on also holds a lock of its own, which the operating system releases when the
process ends. That is how another process tells it from a run that a crash ended.
"""

from __future__ import annotations

import json
import logging
import uuid
from contextlib import ExitStack
from dataclasses import dataclass
from datetime import UTC, datetime
from enum import StrEnum
from typing import TYPE_CHECKING

from pydantic import BaseModel, ConfigDict, ValidationError

from hachi.core.errors import HachiError
from hachi.core.security import redact_secrets
from hachi.core.storage import atomic_write_json, file_lock

if TYPE_CHECKING:
    from collections.abc import Collection
    from pathlib import Path

logger = logging.getLogger(__name__)

_KEPT_PER_SCHEDULE = 20
_MAX_DETAIL_CHARACTERS = 1_000


class RunOutcome(StrEnum):
    """How a run of a schedule ended, or that it goes on."""

    RUNNING = "running"
    COMPLETED = "completed"
    REFUSED = "refused"  # The turn ended, but Hachi refused something it tried.
    LIMIT = "limit"  # A spending, step, or time limit stopped it.
    FAILED = "failed"
    WAITING = "waiting"  # It suspended itself until something happens.
    INTERRUPTED = "interrupted"  # Hachi stopped, was killed, or crashed during the run.


@dataclass(frozen=True, slots=True)
class RunResult:
    """How a run ended, as the code that did the run reports it.

    Attributes:
        outcome: How it ended.
        detail: Why it didn't complete, for a person. Empty for a completed run.
        session_id: The saved conversation that holds the run's messages, if there is one.
        cost_usd: What the run cost, or None if that isn't known.
    """

    outcome: RunOutcome = RunOutcome.COMPLETED
    detail: str = ""
    session_id: str | None = None
    cost_usd: float | None = None


_LOST = RunResult(
    RunOutcome.INTERRUPTED,
    "Hachi stopped or crashed during this run. It isn't repeated, because it may have done "
    "a part of its task already.",
)


class RunNotStartedError(HachiError):
    """The run ended before its task began, so the schedule is still due."""


class ScheduleRun(BaseModel):
    """One run of a schedule, as the file keeps it.

    It holds no text from the task or the reply, which are in the conversation.

    Attributes:
        run_id: The run.
        schedule_id: The schedule that it is a run of.
        slot: Which lock its process holds while the run goes on.
        started_at: When it started, as an ISO datetime.
        finished_at: When it ended, or None if it goes on or nobody saw it end.
        outcome: How it ended.
        detail: Why it didn't complete.
        session_id: The saved conversation that holds its messages.
        cost_usd: What it cost.
    """

    model_config = ConfigDict(frozen=True)

    run_id: str
    schedule_id: str
    slot: int
    started_at: str
    finished_at: str | None = None
    outcome: RunOutcome = RunOutcome.RUNNING
    detail: str = ""
    session_id: str | None = None
    cost_usd: float | None = None


class RunLog:
    """The runs in one file. Its caller holds the schedules' lock around every call."""

    def __init__(self, path: Path) -> None:
        """Use the file at *path*, which doesn't have to exist.

        Args:
            path: The JSON file.
        """
        self._path = path
        self._runs: list[ScheduleRun] = []
        self._held: dict[str, ExitStack[bool | None]] = {}  # By schedule, for this log's runs.

    def refresh(self) -> None:
        """Read the file again, because another process may have changed it."""
        try:
            entries = json.loads(self._path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            entries = []
        except (OSError, ValueError, RecursionError) as exc:
            logger.warning("Could not read the runs of the schedules in %s: %s", self._path, exc)
            return
        self._runs = _parse(entries)

    def of(self, schedule_id: str) -> list[ScheduleRun]:
        """Return the runs of a schedule, newest first."""
        return [run for run in reversed(self._runs) if run.schedule_id == schedule_id]

    def is_running(self, schedule_id: str) -> bool:
        """Return whether a run of the schedule goes on, in any process."""
        return any(run.outcome is RunOutcome.RUNNING for run in self.of(schedule_id))

    def lost(self) -> list[ScheduleRun]:
        """Return the runs whose process ended before they did."""
        running = [run for run in self._runs if run.outcome is RunOutcome.RUNNING]
        return [run for run in running if not self._is_held(run.slot)]

    def start(self, schedule_id: str, now: datetime) -> None:
        """Save that a run of the schedule goes on in this process.

        Args:
            schedule_id: The schedule, which has no other run that goes on.
            now: When the run starts.
        """
        slot = 0
        while (lock := self._hold(slot)) is None:
            slot += 1
        self._held[schedule_id] = lock
        run = ScheduleRun(
            run_id=uuid.uuid4().hex,
            schedule_id=schedule_id,
            slot=slot,
            started_at=now.isoformat(),
        )
        try:
            self._save([*self._runs, run])
        except OSError:
            self._release(schedule_id)
            raise

    def finish(self, schedule_id: str, result: RunResult) -> None:
        """Save how the schedule's run ended, and stop holding its lock."""
        now = datetime.now(UTC).isoformat()
        self._settle(
            schedule_id,
            [_end(run, result, now) if _goes_on(run, schedule_id) else run for run in self._runs],
        )

    def drop(self, schedule_id: str) -> None:
        """Forget the schedule's run, which never began, and stop holding its lock."""
        self._settle(schedule_id, [run for run in self._runs if not _goes_on(run, schedule_id)])

    def mark_lost(self, lost: ScheduleRun) -> None:
        """Save that a run from :meth:`lost` was interrupted. Nobody saw when it ended."""
        self._save([_end(run, _LOST, None) if run is lost else run for run in self._runs])

    def keep_only(self, schedule_ids: Collection[str]) -> None:
        """Drop the runs of every other schedule, which was removed."""
        kept = [run for run in self._runs if run.schedule_id in schedule_ids]
        if len(kept) < len(self._runs):
            self._save(kept)

    def _hold(self, slot: int) -> ExitStack[bool | None] | None:
        """Take the lock of *slot*, or return None if a run that goes on has it."""
        lock: ExitStack[bool | None] = ExitStack()
        path = self._path.with_name(f"{self._path.name}.run-{slot}")
        try:
            lock.enter_context(file_lock(path, blocking=False))
        except BlockingIOError:
            return None
        return lock

    def _is_held(self, slot: int) -> bool:
        lock = self._hold(slot)
        if lock is None:
            return True
        lock.close()
        return False

    def _settle(self, schedule_id: str, runs: list[ScheduleRun]) -> None:
        try:
            self._save(runs)
        finally:
            self._release(schedule_id)

    def _release(self, schedule_id: str) -> None:
        if (lock := self._held.pop(schedule_id, None)) is not None:
            lock.close()

    def _save(self, runs: list[ScheduleRun]) -> None:
        """Write *runs* without the oldest ones of a schedule that has too many."""
        counts: dict[str, int] = {}
        kept: list[ScheduleRun] = []
        for run in reversed(runs):
            counts[run.schedule_id] = counts.get(run.schedule_id, 0) + 1
            if counts[run.schedule_id] <= _KEPT_PER_SCHEDULE:
                kept.append(run)
        kept.reverse()
        atomic_write_json(self._path, [run.model_dump(mode="json") for run in kept])
        self._runs = kept


def _goes_on(run: ScheduleRun, schedule_id: str) -> bool:
    return run.schedule_id == schedule_id and run.outcome is RunOutcome.RUNNING


def _end(run: ScheduleRun, result: RunResult, finished_at: str | None) -> ScheduleRun:
    return run.model_copy(
        update={
            "finished_at": finished_at,
            "outcome": result.outcome,
            "detail": redact_secrets(result.detail)[0][:_MAX_DETAIL_CHARACTERS],
            "session_id": result.session_id,
            "cost_usd": result.cost_usd,
        }
    )


def _parse(entries: object) -> list[ScheduleRun]:
    """Return the entries that are runs. A newer Hachi may have written others."""
    runs = []
    for entry in entries if isinstance(entries, list) else []:
        try:
            runs.append(ScheduleRun.model_validate(entry))
        except ValidationError as exc:
            logger.debug("Skipped a run of a schedule that can't be read: %s", exc)
    return runs
