"""Finds the schedule that a command names, and says when it runs."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import TYPE_CHECKING

import typer
from rich.console import Console
from rich.markup import escape

from hachi.core.config import resolve_tzinfo

if TYPE_CHECKING:
    from hachi.jobs.scheduler import Scheduler

errors = Console(stderr=True)


def find_schedule_id(scheduler: Scheduler, wanted: str) -> str:
    """Return the id of the schedule that *wanted* names.

    Args:
        scheduler: Where to look.
        wanted: A schedule's name, its id, or the start of its id.

    Returns:
        The whole id, or *wanted* itself when no schedule matches.

    Raises:
        typer.Exit: More than one schedule matches, so the command can't choose.
    """
    schedules = list(scheduler.list_schedules())
    if not wanted or any(s.schedule_id == wanted for s in schedules):
        return wanted
    matches = [s for s in schedules if s.name == wanted] or [
        s for s in schedules if s.schedule_id.startswith(wanted)
    ]
    if len(matches) > 1:
        errors.print(f"[red]Several schedules match[/red] {escape(repr(wanted))}. Use an id:")
        for schedule in matches:
            errors.print(f"  {schedule.schedule_id}  {escape(schedule.name)}", soft_wrap=True)
        raise typer.Exit(1)
    return matches[0].schedule_id if matches else wanted


def on_this_clock(run_at: str) -> str:
    """Return *run_at* with an offset; a time without one is on this computer's clock.

    Raises:
        ValueError: If *run_at* isn't an ISO date and time.
    """
    moment = datetime.fromisoformat(run_at)
    return (moment if moment.tzinfo else moment.replace(tzinfo=resolve_tzinfo())).isoformat()


def describe_next_run(next_run: str | None) -> str:
    """Return the time of the next run in UTC and on the user's clock."""
    if next_run is None:
        return "(none)"
    moment = datetime.fromisoformat(next_run).astimezone(UTC)
    here = moment.astimezone(resolve_tzinfo())
    return f"{moment:%Y-%m-%d %H:%M} UTC ({here:%Y-%m-%d %H:%M} in your time zone)"
