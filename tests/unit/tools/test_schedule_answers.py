"""What the schedule tools make of a time, and what they tell the model (BB-487, BB-773)."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta, timezone
from typing import TYPE_CHECKING

import pytest

from hachi.core.agent import ToolRegistry
from hachi.core.llm import ToolCall
from hachi.jobs.scheduler import Scheduler, ScheduleStore
from hachi.tools.schedule_tools import register_schedule_tools

if TYPE_CHECKING:
    from pathlib import Path


@pytest.mark.parametrize(
    ("deliver_to", "place"), [("chat", "conversation of its own"), ("log", "hachi schedule show")]
)
def test_the_answer_says_when_a_schedule_runs_and_where_its_result_is(
    tmp_path: Path, deliver_to: str, place: str
) -> None:
    registry = ToolRegistry()
    register_schedule_tools(registry, Scheduler(ScheduleStore(tmp_path / "schedules.json")))
    details = {"name": "stretch", "task": "Say it.", "kind": "interval", "interval_seconds": 60}
    call = ToolCall(id="1", name="create_schedule", input={**details, "deliver_to": deliver_to})

    answer = json.loads(str(registry.execute(call)))

    assert answer["status"] == "scheduled"
    assert "only while Hachi is open" in answer["note"]
    assert "hachi daemon install" in answer["note"]
    assert place in answer["note"]


@pytest.fixture
def scheduler(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Scheduler:
    monkeypatch.setenv("HACHI_TIMEZONE", "Asia/Kolkata")  # UTC+05:30, without summer time.
    return Scheduler(ScheduleStore(tmp_path / "schedules.json"))


def _call(scheduler: Scheduler, tool: str, **tool_input: object) -> str:
    registry = ToolRegistry()
    register_schedule_tools(registry, scheduler)
    return str(registry.execute(ToolCall(id="1", name=tool, input=dict(tool_input))))


def test_a_cron_time_is_on_the_clock_of_the_user(scheduler: Scheduler) -> None:
    """BB-773: "weekdays at 8" ran at 13:30 in India, because the tool read it as UTC."""
    asked = {"name": "vitamins", "task": "Say it.", "kind": "cron", "cron": "0 8 * * 1-5"}

    answer = json.loads(_call(scheduler, "create_schedule", **asked))

    [schedule] = scheduler.list_schedules()
    assert schedule.next_run is not None
    next_run = datetime.fromisoformat(schedule.next_run)
    assert (next_run.hour, next_run.minute) == (2, 30)
    here = next_run.astimezone(timezone(timedelta(hours=5, minutes=30)))
    assert answer["next_run"] == f"{here:%A, %Y-%m-%d} 08:00 (UTC+05:30)"


@pytest.mark.parametrize(
    ("run_at", "in_utc"),
    [
        ("2099-01-05T08:00:00", "2099-01-05T02:30:00+00:00"),
        ("2099-01-05T08:00:00+05:30", "2099-01-05T02:30:00+00:00"),
        ("2099-01-05T08:00:00Z", "2099-01-05T08:00:00+00:00"),
    ],
)
def test_a_single_time_without_an_offset_is_on_the_clock_of_the_user(
    scheduler: Scheduler, run_at: str, in_utc: str
) -> None:
    _call(scheduler, "create_schedule", name="call", task="Say it.", kind="once", run_at=run_at)

    [schedule] = scheduler.list_schedules()
    assert schedule.next_run is not None
    assert datetime.fromisoformat(schedule.next_run) == datetime.fromisoformat(in_utc)


def test_a_time_that_is_not_one_is_refused(scheduler: Scheduler) -> None:
    asked = {"name": "call", "task": "Say it.", "kind": "once", "run_at": "tomorrow at 8"}

    assert json.loads(_call(scheduler, "create_schedule", **asked))["status"] == "error"
    assert scheduler.list_schedules() == []


def test_the_list_shows_when_each_schedule_runs_on_the_clock_of_the_user(
    scheduler: Scheduler,
) -> None:
    now = datetime(2099, 1, 5, 0, 0, tzinfo=UTC)
    scheduler.add(name="old", task="Say it.", kind="cron", cron="0 8 * * *", now=now)

    [shown] = json.loads(_call(scheduler, "list_schedules"))

    assert shown["next_run"] == "Monday, 2099-01-05 13:30 (UTC+05:30)"


def test_a_reminder_for_a_time_that_is_over_is_refused(scheduler: Scheduler) -> None:
    """BB-852: a birthday in March of the past year came at once, and in March nothing did."""
    over = (datetime.now(UTC) - timedelta(days=2)).isoformat()
    asked = {"name": "birthday", "task": "Say it.", "kind": "once", "run_at": over}

    answer = json.loads(_call(scheduler, "create_schedule", **asked))

    assert answer["status"] == "error"
    assert "is over. Now it is" in answer["reason"]
    assert scheduler.list_schedules() == []


@pytest.mark.parametrize(
    ("task", "distance"),
    [
        ("Their visa ends on 1 March {year}.", ", 5 days before Tuesday, {year}-03-01"),
        ("The visa ends on March 1st, {year}, in Goa.", "5 days before Tuesday, {year}-03-01"),
        ("The birthday is on Mar 3.", "7 days before Thursday, {year}-03-03"),
        ("Ask how 23 February went.", "1 day after Wednesday, {year}-02-23"),
        ("Due 25 February, the visa on 1 March.", "1 day before Friday, {year}-02-25 and 5 days"),
    ],
)
def test_the_answer_tells_how_far_a_named_date_is(
    scheduler: Scheduler, task: str, distance: str
) -> None:
    """BB-853: "one week before 1 March" was 24 or 25 February in 7 of 8 chats."""
    year = 2050
    asked = {"name": "visa", "task": task.format(year=year), "kind": "once"}

    text = _call(scheduler, "create_schedule", **asked, run_at=f"{year}-02-24T09:00:00")

    answer = json.loads(text)
    assert distance.format(year=year) in answer["next_run"]
    assert "cancel_schedule" in answer["check"]


def test_the_answer_names_the_usual_dates_to_copy(scheduler: Scheduler) -> None:
    asked = {"name": "visa", "task": "The visa ends on 2050-03-01.", "kind": "once"}

    wrong = _call(scheduler, "create_schedule", **asked, run_at="2050-02-24T09:00:00")
    right = _call(scheduler, "create_schedule", **asked, run_at="2050-02-22T09:00:00")

    assert "one week before is 2050-02-22, two weeks before is 2050-02-15" in wrong
    assert "one week before is" not in right
    assert "7 days before Tuesday, 2050-03-01" in right


@pytest.mark.parametrize(
    "task",
    ["Drink water.", "It is on 24 February.", "Call 555-0142, room 30, February.", "31 April"],
)
def test_a_task_without_another_date_needs_no_check(scheduler: Scheduler, task: str) -> None:
    asked = {"name": "note", "task": task, "kind": "once", "run_at": "2050-02-24T09:00:00"}

    assert "check" not in json.loads(_call(scheduler, "create_schedule", **asked))


@pytest.mark.parametrize(
    "task",
    [
        "The visa expires on 1 March, and it's now one week before that.",
        "Their visa expires in 1 week, on 2050-03-01.",
        "The visa ends on March 1st, 2050. Exactly seven days remain.",
        "Visa: 1 March 2050 (a week left).",
    ],
)
def test_a_reminder_that_contradicts_its_task_is_refused(scheduler: Scheduler, task: str) -> None:
    """BB-857: the task said "one week before", but the reminder was set 5 days before."""
    asked = {"name": "visa", "task": task, "kind": "once"}

    refused = _call(scheduler, "create_schedule", **asked, run_at="2050-02-24T09:00:00")
    accepted = _call(scheduler, "create_schedule", **asked, run_at="2050-02-22T09:00:00")

    assert json.loads(refused)["status"] == "error"
    assert "2050-02-24 is 5 days before Tuesday, 2050-03-01" in refused
    assert "7 days before is 2050-02-22" in refused
    assert json.loads(accepted)["status"] == "scheduled"
    assert len(scheduler.list_schedules()) == 1


@pytest.mark.parametrize(
    "task",
    [
        "The visa ends on 1 March 2050. The renewal takes two weeks.",
        "The visa ends on 1 March 2050. Check it for 3 days.",
        "Ask about the trip of one week before 1 February 2050.",
        "In 5 days, on 1 March, the visa ends. In one week, the flight goes.",
    ],
)
def test_another_time_span_in_the_task_contradicts_nothing(scheduler: Scheduler, task: str) -> None:
    asked = {"name": "visa", "task": task, "kind": "once", "run_at": "2050-02-24T09:00:00"}

    assert json.loads(_call(scheduler, "create_schedule", **asked))["status"] == "scheduled"


def test_a_number_of_days_from_today_contradicts_nothing(scheduler: Scheduler) -> None:
    now = datetime.now().astimezone()
    end = (now + timedelta(days=40)).date()
    task = f"The user asked for this in 3 days. The visa ends on {end}."
    asked = {"name": "visa", "task": task, "kind": "once"}

    answer = _call(
        scheduler, "create_schedule", **asked, run_at=(now + timedelta(days=3)).isoformat()
    )

    assert json.loads(answer)["status"] == "scheduled"


def test_an_unknown_kind_is_answered_with_the_kinds_that_exist(scheduler: Scheduler) -> None:
    """BB-859: the model tried "reminder", "alert", and "event", and then made it yearly."""
    asked = {"name": "visa", "task": "Renew it.", "run_at": "2050-02-24T09:00:00"}

    answer = _call(scheduler, "create_schedule", **asked, kind="reminder")

    assert json.loads(answer)["status"] == "error"
    for each in ("'once' with run_at", "'interval' with interval_seconds", "'cron' with cron"):
        assert each in answer
