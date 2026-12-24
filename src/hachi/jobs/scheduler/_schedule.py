"""The schedule model: how a schedule recurs and when it fires next."""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime, timedelta
from enum import StrEnum
from typing import Any

from hachi.jobs.scheduler._cron import cron_next


class ScheduleKind(StrEnum):
    """How a schedule recurs."""

    ONCE = "once"  # fire a single time at run_at
    INTERVAL = "interval"  # fire every interval_seconds
    CRON = "cron"  # fire on a 5-field cron expression

    @classmethod
    def _missing_(cls, value: object) -> ScheduleKind | None:
        """Say which kinds exist, because a model goes on guessing otherwise (BB-859)."""
        raise ValueError(
            f"There is no kind '{value}'. Use 'once' with run_at for a single time, 'interval' "
            "with interval_seconds, or 'cron' with cron."
        )


def _now() -> datetime:
    return datetime.now(UTC)


def _parse_dt(value: str) -> datetime:
    """Parse an ISO datetime, assuming UTC if no timezone is present."""
    dt = datetime.fromisoformat(value)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=UTC)
    return dt


@dataclass(slots=True)
class Schedule:
    """A recurring (or one-shot) proactive task."""

    schedule_id: str
    name: str
    task: str  # the instruction handed to the proactive agent when it fires
    kind: ScheduleKind

    # kind-specific timing
    run_at: str | None = None  # ONCE: ISO datetime
    interval_seconds: int | None = None  # INTERVAL
    cron: str | None = None  # CRON: 5-field expression

    # Timezone for cron evaluation (IANA name, "local", or "utc").
    # "utc" preserves existing behavior; "local" fires at the local wall clock.
    timezone: str = "utc"

    # delivery of the result
    deliver_to: str = "chat"  # "chat" | "webhook" | "log"
    webhook_url: str | None = None

    # optional condition: name of a haiku-class skill that must return "true" before firing
    condition_skill: str | None = None

    # bookkeeping
    enabled: bool = True
    created_at: str = field(default_factory=lambda: _now().isoformat())
    last_run: str | None = None
    next_run: str | None = None
    run_count: int = 0
    max_retries: int = 3

    def compute_next(self, after: datetime) -> datetime | None:
        """Compute the next fire time strictly after ``after`` (None if finished).

        For CRON schedules the next time is computed in the schedule's ``timezone``
        so that the cron fields are matched against local wall-clock time.
        """
        if self.kind == ScheduleKind.ONCE:
            if self.run_count > 0 or not self.run_at:
                return None
            return _parse_dt(self.run_at)
        if self.kind == ScheduleKind.INTERVAL:
            if not self.interval_seconds:
                return None
            base = _parse_dt(self.last_run) if self.last_run else _parse_dt(self.created_at)
            nxt = base + timedelta(seconds=self.interval_seconds)
            # Catch up without firing in a storm if ticks were missed.
            while nxt <= after:
                nxt += timedelta(seconds=self.interval_seconds)
            return nxt
        if self.kind == ScheduleKind.CRON and self.cron:
            return cron_next(self.cron, after, tz_name=self.timezone)
        return None

    def is_due(self, now: datetime) -> bool:
        return self.enabled and self.next_run is not None and _parse_dt(self.next_run) <= now

    def to_dict(self) -> dict[str, Any]:
        data = asdict(self)
        data["kind"] = self.kind.value
        return data

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> Schedule:
        data = dict(data)
        data["kind"] = ScheduleKind(data["kind"])
        # Tolerate persisted records from before condition_skill/timezone were added.
        data.setdefault("condition_skill", None)
        data.setdefault("timezone", "utc")
        return cls(**data)
