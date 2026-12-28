"""Scheduling tools: let the agent set up proactive, recurring tasks.

These expose the :class:`~hachi.jobs.scheduler.Scheduler` to the LLM so it can
schedule work to run later or on a recurring basis (cron / interval / one-shot),
delivered to chat or a webhook. A separate runner (the ``hachi schedule
run-due`` command or a daemon) actually fires due schedules through the agent.
"""

from __future__ import annotations

import json
from collections.abc import Callable
from datetime import UTC, datetime, timedelta

from hachi.core.agent import ToolRegistry
from hachi.core.config import resolve_tzinfo
from hachi.core.memory import note_reminder
from hachi.jobs.scheduler import Schedule, ScheduleKind, Scheduler
from hachi.tools._named_dates import describe_distances, find_doubt

# The model can't know this, and promises a reminder that nothing is left to send (BB-487).
_WHEN_IT_RUNS = (
    "It runs only while Hachi is open (the web app, the terminal app, or hachi gateway). "
    "To keep it running without them, the user can run: hachi daemon install."
)
_WHERE_THE_RESULT_IS = {
    "chat": "Each result appears in a conversation of its own, not in this one.",
    "webhook": "Each result goes to the webhook.",
    "log": "The user sees each result with: hachi schedule show.",
}


_A_MOMENT = timedelta(minutes=2)


def _with_offset(run_at: str, text: str) -> str:
    """Return *run_at* with an offset; a time without one is on the user's clock (BB-773).

    Raises:
        ValueError: If that time is over, because the scheduler would run the task at once, or if
            it seems to be the wrong hour or the wrong day for the date that *text* names.
    """
    try:
        moment = datetime.fromisoformat(run_at)
    except ValueError:
        return run_at  # The scheduler refuses it, and says why.
    zone = resolve_tzinfo()
    here = moment if moment.tzinfo else moment.replace(tzinfo=zone)
    on_clock, now = here.astimezone(zone), datetime.now(zone)
    if on_clock.utcoffset() and not here.utcoffset():
        # The model then tells the user the same hour on their own clock (BB-862).
        raise ValueError(
            f"{run_at} is in UTC, which is {on_clock:%Y-%m-%d %H:%M} for the user. Give the time "
            "on the user's clock, without an offset."
        )
    # In UTC, because one hour in autumn comes twice on the clock.
    if here.astimezone(UTC) < now.astimezone(UTC) - _A_MOMENT:
        raise ValueError(f"{on_clock:%Y-%m-%d %H:%M} is over. Now it is {now:%A, %Y-%m-%d %H:%M}.")
    if doubt := find_doubt(on_clock.date(), text, today=now.date()):
        raise ValueError(doubt)
    return here.isoformat()


def _describe_next_run(schedule: Schedule) -> str | None:
    """Return the day and the time of a run on the user's clock, for the model to repeat.

    For a single run, it says how far that is from the dates in the task.
    """
    if schedule.next_run is None:
        return None
    here = datetime.fromisoformat(schedule.next_run).astimezone(resolve_tzinfo())
    is_single = schedule.kind is ScheduleKind.ONCE
    distances = (
        describe_distances(here.date(), f"{schedule.name}. {schedule.task}") if is_single else ""
    )
    described = _describe_time(here)
    return f"{described}, {distances}" if distances else described


def _describe_time(here: datetime) -> str:
    return f"{here:%A, %Y-%m-%d %H:%M} (UTC{here.isoformat()[-6:]})"


def _refuse_a_double(scheduler: Scheduler, name: str) -> None:
    """Send a model that moves a reminder to the one that would stay at its old time.

    Raises:
        ValueError: If a schedule with this name still runs.
    """
    for schedule in scheduler.list_schedules():
        is_same = schedule.name.strip().casefold() == name.strip().casefold()
        if is_same and schedule.enabled and schedule.next_run is not None:
            here = datetime.fromisoformat(schedule.next_run).astimezone(resolve_tzinfo())
            raise ValueError(
                f"There is already a schedule {schedule.name!r} for {_describe_time(here)} "
                f"(ID {schedule.schedule_id}). To move or change it, call cancel_schedule with "
                "that ID, and then create_schedule again. For a second one, give it another name."
            )


def _make_schedule_task(scheduler: Scheduler) -> Callable[..., str]:
    def schedule_task(
        name: str,
        task: str,
        kind: str,
        cron: str | None = None,
        interval_seconds: int | None = None,
        run_at: str | None = None,
        deliver_to: str = "chat",
        webhook_url: str | None = None,
    ) -> str:
        try:
            _refuse_a_double(scheduler, name)
            if kind == ScheduleKind.ONCE and run_at:
                run_at = _with_offset(run_at, f"{name}. {task}")
            schedule = scheduler.add(
                name=name,
                task=task,
                kind=kind,
                cron=cron,
                interval_seconds=interval_seconds,
                run_at=run_at,
                timezone="local",
                deliver_to=deliver_to,
                webhook_url=webhook_url,
            )
        except ValueError as e:
            return json.dumps({"status": "error", "reason": str(e)})
        note_reminder()
        return json.dumps(
            {
                "status": "scheduled",
                "schedule_id": schedule.schedule_id,
                "name": schedule.name,
                "next_run": _describe_next_run(schedule),
                "note": f"{_WHEN_IT_RUNS} {_WHERE_THE_RESULT_IS.get(schedule.deliver_to, '')}",
            },
            indent=2,
        )

    return schedule_task


def _make_list_schedules(scheduler: Scheduler) -> Callable[[], str]:
    def list_schedules() -> str:
        items = [
            {
                "schedule_id": s.schedule_id,
                "name": s.name,
                "kind": s.kind.value,
                "task": s.task,
                "next_run": _describe_next_run(s),
                "enabled": s.enabled,
                "run_count": s.run_count,
            }
            for s in scheduler.list_schedules()
        ]
        if not items:
            return "No schedules are configured."
        return json.dumps(items, indent=2)

    return list_schedules


def _make_cancel_schedule(scheduler: Scheduler) -> Callable[[str], str]:
    def cancel_schedule(schedule_id: str) -> str:
        ok = scheduler.cancel(schedule_id)
        if ok:
            note_reminder()
        return json.dumps(
            {"status": "cancelled" if ok else "not_found", "schedule_id": schedule_id}
        )

    return cancel_schedule


SCHEDULE_TASK_SCHEMA = {
    "name": "create_schedule",
    "description": (
        # prose: off
        "Create a proactive schedule — run a task later or on a recurring basis without the user "
        # prose: on
        "having to ask each time. Use for reminders, daily briefings, periodic checks, etc. "
        "Choose kind='cron' with a 5-field cron expression (e.g. '0 9 * * 1-5' = weekdays 9am), "
        "kind='interval' with interval_seconds, or kind='once' with run_at (ISO datetime). The "
        "`task` is the instruction you'll be given when it fires. Give times on the user's clock: "
        "their current local time zone counts, so don't convert them to UTC."
    ),
    "input_schema": {
        "type": "object",
        "properties": {
            "name": {"type": "string", "description": "Short human-readable schedule name."},
            "task": {
                "type": "string",
                "description": "The instruction to execute when the schedule fires.",
            },
            "kind": {
                "type": "string",
                "enum": ["cron", "interval", "once"],
                "description": "Recurrence type.",
            },
            "cron": {"type": "string", "description": "5-field cron expression (kind='cron')."},
            "interval_seconds": {
                "type": "integer",
                "description": "Seconds between runs (kind='interval').",
            },
            "run_at": {
                "type": "string",
                "description": "ISO datetime for a one-shot run (kind='once').",
            },
            "deliver_to": {
                "type": "string",
                "enum": ["chat", "webhook", "log"],
                "description": "Where the result is delivered (default chat).",
            },
            "webhook_url": {
                "type": "string",
                "description": "Webhook URL when deliver_to='webhook'.",
            },
        },
        "required": ["name", "task", "kind"],
    },
}

LIST_SCHEDULES_SCHEMA = {
    "name": "list_schedules",
    "description": "List all configured proactive schedules and when each next runs.",
    "input_schema": {"type": "object", "properties": {}, "required": []},
}

CANCEL_SCHEDULE_SCHEMA = {
    "name": "delete_schedule",
    "description": (
        "Delete (cancel/remove) a proactive schedule by its schedule_id. "
        "Also callable as cancel_schedule. Use list_schedules first to find the id."
    ),
    "input_schema": {
        "type": "object",
        "properties": {
            "schedule_id": {"type": "string", "description": "The id of the schedule to cancel."}
        },
        "required": ["schedule_id"],
    },
}


_CANCEL_ALIAS_SCHEMA = {
    **CANCEL_SCHEDULE_SCHEMA,
    "name": "cancel_schedule",
    # prose: off
    "description": "Alias for delete_schedule — cancel a proactive schedule by its schedule_id.",
    # prose: on
}


def register_schedule_tools(registry: ToolRegistry, scheduler: Scheduler) -> None:
    """Mount the scheduling tools onto the provided ToolRegistry."""
    registry.register(SCHEDULE_TASK_SCHEMA, _make_schedule_task(scheduler))
    registry.register(LIST_SCHEDULES_SCHEMA, _make_list_schedules(scheduler))
    registry.register(CANCEL_SCHEDULE_SCHEMA, _make_cancel_schedule(scheduler))
    registry.register(_CANCEL_ALIAS_SCHEMA, _make_cancel_schedule(scheduler))
