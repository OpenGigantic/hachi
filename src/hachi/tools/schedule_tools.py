"""Scheduling tools: let the agent set up proactive, recurring tasks.

These expose the :class:`~hachi.jobs.scheduler.Scheduler` to the LLM so it can
schedule work to run later or on a recurring basis (cron / interval / one-shot),
delivered to chat or a webhook. A separate runner (the ``hachi schedule
run-due`` command or a daemon) actually fires due schedules through the agent.
"""

from __future__ import annotations

import json
from collections.abc import Callable
from datetime import datetime, timedelta

from hachi.core.agent import ToolRegistry
from hachi.core.config import resolve_tzinfo
from hachi.core.memory import note_reminder
from hachi.jobs.scheduler import Schedule, ScheduleKind, Scheduler
from hachi.tools._named_dates import describe_distances, find_contradiction, name_usual_dates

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
_IF_IT_DIFFERS = (
    "If the user asked for another distance, call cancel_schedule for this one and create it again."
)
_NOT_SET = (
    "Nothing was scheduled. Call this again with the time that the user asked for. If the time is "
    "right, correct the task."
)


def _with_offset(run_at: str, text: str) -> str:
    """Return *run_at* with an offset; a time without one is on the user's clock (BB-773).

    Raises:
        ValueError: If that time is over, because the scheduler would run the task at once, or if
            *text* says "in one week" about a date that is five days later.
    """
    try:
        moment = datetime.fromisoformat(run_at)
    except ValueError:
        return run_at  # The scheduler refuses it, and says why.
    here = moment if moment.tzinfo else moment.replace(tzinfo=resolve_tzinfo())
    now = datetime.now(here.tzinfo)
    if here < now - _A_MOMENT:
        raise ValueError(f"{here:%Y-%m-%d %H:%M} is over. Now it is {now:%A, %Y-%m-%d %H:%M}.")
    zone = resolve_tzinfo()
    days = [each.astimezone(zone).date() for each in (here, now)]
    if contradiction := find_contradiction(days[0], text, today=days[1]):
        raise ValueError(f"The task contradicts its time: {contradiction} {_NOT_SET}")
    return run_at if moment.tzinfo else here.isoformat()


def _describe_single_run(schedule: Schedule) -> dict[str, str]:
    """Return the time of a run, with how far it is from the dates that its task names."""
    if schedule.kind is not ScheduleKind.ONCE or schedule.next_run is None:
        return {}
    day = datetime.fromisoformat(schedule.next_run).astimezone(resolve_tzinfo()).date()
    text = f"{schedule.name}. {schedule.task}"
    if not (distances := describe_distances(day, text)):
        return {}
    check = f"{_IF_IT_DIFFERS} {name_usual_dates(day, text)}".rstrip()
    return {
        "next_run": f"{_describe_next_run(schedule.next_run)}, {distances}",
        "check": check,
    }


def _describe_next_run(next_run: str | None) -> str | None:
    """Return the day and the time of a run on the user's clock, for the model to repeat."""
    if next_run is None:
        return None
    here = datetime.fromisoformat(next_run).astimezone(resolve_tzinfo())
    return f"{here:%A, %Y-%m-%d %H:%M} (UTC{here.isoformat()[-6:]})"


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
                "next_run": _describe_next_run(schedule.next_run),
                **_describe_single_run(schedule),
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
                "next_run": _describe_next_run(s.next_run),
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
