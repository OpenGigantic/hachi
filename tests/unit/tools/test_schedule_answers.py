"""What the schedule tools make of a time, and what they tell the model (BB-487, BB-773)."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta, timezone
from typing import TYPE_CHECKING

import pytest

from hachi.core.agent import ToolRegistry
from hachi.core.config import resolve_tzinfo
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
        ("2099-01-05T08:00:00+01:00", "2099-01-05T07:00:00+00:00"),
    ],
)
def test_a_single_time_without_an_offset_is_on_the_clock_of_the_user(
    scheduler: Scheduler, run_at: str, in_utc: str
) -> None:
    _call(scheduler, "create_schedule", name="call", task="Say it.", kind="once", run_at=run_at)

    [schedule] = scheduler.list_schedules()
    assert schedule.next_run is not None
    assert datetime.fromisoformat(schedule.next_run) == datetime.fromisoformat(in_utc)


@pytest.mark.parametrize("run_at", ["2099-01-05T08:00:00Z", "2099-01-05T08:00:00+00:00"])
def test_a_time_in_utc_is_sent_back(scheduler: Scheduler, run_at: str) -> None:
    """BB-862: a reminder "at 9" was set for 9:00 UTC, which is 14:30, and announced for 9:00."""
    asked = {"name": "call", "task": "Say it.", "kind": "once", "run_at": run_at}

    answer = json.loads(_call(scheduler, "create_schedule", **asked))

    assert answer["status"] == "error"
    assert "which is 2099-01-05 13:30 for the user" in answer["reason"]
    assert scheduler.list_schedules() == []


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
    over = (datetime.now().astimezone() - timedelta(days=2)).replace(tzinfo=None).isoformat()
    asked = {"name": "birthday", "task": "Say it.", "kind": "once", "run_at": over}

    answer = json.loads(_call(scheduler, "create_schedule", **asked))

    assert answer["status"] == "error"
    assert "is over. Now it is" in answer["reason"]
    assert scheduler.list_schedules() == []


@pytest.mark.parametrize(
    ("task", "distance"),
    [
        ("Their visa ends on 1 March 2050.", ", 7 days before Tuesday, 2050-03-01"),
        ("The visa ends on March 1st, 2050, in Goa.", ", 7 days before Tuesday, 2050-03-01"),
        ("The birthday is on Mar 8.", ", 14 days before Tuesday, 2050-03-08"),
        ("Ask how 21 February went.", ", 1 day after Monday, 2050-02-21"),
        ("Due 25 February, the visa on 1 March.", ", 3 days before Friday, 2050-02-25 and 7 days"),
        ("Drink water.", "(UTC"),
        ("It is on 22 February.", "(UTC"),
        ("Call 555-0142, room 30, February.", "(UTC"),
        ("31 April", "(UTC"),
        ("Ask whether 12 may join the dinner.", "(UTC"),
        ("Pack for the flight on 1 March 0830.", ", 7 days before Tuesday, 2050-03-01"),
    ],
)
def test_the_answer_tells_how_far_a_named_date_is(
    scheduler: Scheduler, task: str, distance: str
) -> None:
    asked = {"name": "note", "task": task, "kind": "once", "run_at": "2050-02-22T09:00:00"}

    answer = json.loads(_call(scheduler, "create_schedule", **asked))

    assert distance in answer["next_run"]
    assert ("before" in answer["next_run"]) == ("before" in distance)


@pytest.mark.parametrize(
    "task",
    [
        "Their visa ends on 1 March 2050.",
        "The visa expires on 1 March, and it's now one week before that.",
        "Their visa expires in 1 week, on 2050-03-01.",
        "The visa ends on March 1st, 2050. Exactly seven days remain.",
        "Visa: 1 March 2050 (a week left).",
    ],
)
def test_a_day_that_seems_wrong_is_refused(scheduler: Scheduler, task: str) -> None:
    """BB-853: "one week before 1 March" was 24 or 25 February in 7 of 8 chats."""
    asked = {"name": "visa", "task": task, "kind": "once"}

    refused = _call(scheduler, "create_schedule", **asked, run_at="2050-02-24T09:00:00")
    accepted = _call(scheduler, "create_schedule", **asked, run_at="2050-02-22T09:00:00")

    assert json.loads(refused)["status"] == "error"
    assert "2050-02-24 is 5 days before Tuesday, 2050-03-01" in refused
    assert "one week before is 2050-02-22, two weeks before is 2050-02-15" in refused
    assert json.loads(accepted)["status"] == "scheduled"
    assert len(scheduler.list_schedules()) == 1


@pytest.mark.parametrize(
    "task",
    [
        "The visa ends on 1 March 2050, 5 days before this.",
        "In 5 days, on 1 March, the visa ends. In one week, the flight goes.",
        "The visa ends on 1 March 2050. The flight is on 5 March.",
        "Pick up the visa that ended on 1 February 2050.",
        "Book the flight for 1 May 2050.",
        "The lease ends on 24 March 2050, one month before that.",
        "The lease ends on 27 March 2050, 31 days before this.",
        "Take the pills twice a day until 3 March 2050.",
        "Train three times a week before the race on 10 March.",
        "The notice must arrive two weeks before the lease ends on 17 March 2050.",
        "The trip starts on 10 March 2050, and the form is processed in 10 days.",
    ],
)
def test_a_day_that_the_user_named_is_kept(scheduler: Scheduler, task: str) -> None:
    asked = {"name": "visa", "task": task, "kind": "once", "run_at": "2050-02-24T09:00:00"}

    assert json.loads(_call(scheduler, "create_schedule", **asked))["status"] == "scheduled"


@pytest.mark.parametrize(
    "task",
    [
        "Your visa ends on 1 March 2050, five days from this reminder (24 February 2050).",
        "Your visa ends on 1 March 2050, 5 days from today.",
        "Pack for the flight on 1 March 2050. Today is the five-day-before reminder.",
        "Order a cake. The birthday is on 8 March 2050, which is 12 days after this reminder.",
        "Order a cake. The birthday is on 8 March 2050, twelve days later.",
    ],
)
def test_the_number_of_days_counts_in_any_words(scheduler: Scheduler, task: str) -> None:
    """BB-1093: the model named the days as the refusal asked, and was refused again."""
    asked = {"name": "visa", "task": task, "kind": "once", "run_at": "2050-02-24T09:00:00"}

    assert json.loads(_call(scheduler, "create_schedule", **asked))["status"] == "scheduled"


@pytest.mark.parametrize(
    ("days", "said"),
    [(1, "The visa ends on"), (3, "The user asked for this in 3 days. It ends on")],
)
def test_a_day_that_counts_from_today_is_kept(scheduler: Scheduler, days: int, said: str) -> None:
    now = datetime.now(resolve_tzinfo())  # A time in UTC is refused, and CI has that clock.
    task = f"{said} {(now + timedelta(days=days + 12)).date()}."
    asked = {"name": "visa", "task": task, "kind": "once"}

    run_at = (now + timedelta(days=days)).isoformat()

    answer = _call(scheduler, "create_schedule", **asked, run_at=run_at)
    assert json.loads(answer)["status"] == "scheduled"


def test_an_unknown_kind_is_answered_with_the_kinds_that_exist(scheduler: Scheduler) -> None:
    """BB-859: the model tried "reminder", "alert", and "event", and then made it yearly."""
    asked = {"name": "visa", "task": "Renew it.", "run_at": "2050-02-24T09:00:00"}

    answer = _call(scheduler, "create_schedule", **asked, kind="reminder")

    assert json.loads(answer)["status"] == "error"
    for each in ("'once' with run_at", "'interval' with interval_seconds", "'cron' with cron"):
        assert each in answer


@pytest.mark.parametrize("day", ["2050-06-30", "2050-07-01", "2050-07-03"])
def test_a_month_or_four_weeks_before_a_date_needs_no_other_words(
    scheduler: Scheduler, day: str
) -> None:
    asked = {"name": "lease", "task": "The lease ends on 31 July 2050.", "kind": "once"}

    answer = _call(scheduler, "create_schedule", **asked, run_at=f"{day}T10:00:00")

    assert json.loads(answer)["status"] == "scheduled"


def test_a_moved_reminder_does_not_stay_at_its_old_time(scheduler: Scheduler) -> None:
    """BB-895: "make that two weeks before" left the reminder one week before too."""
    call_mom = {"name": "Call mom", "task": "Say it.", "kind": "once"}
    _call(scheduler, "create_schedule", **call_mom, run_at="2099-01-05T08:00:00")
    [old] = scheduler.list_schedules()
    moved = {**call_mom, "name": "call mom ", "run_at": "2099-01-04T08:00:00"}

    refused = json.loads(_call(scheduler, "create_schedule", **moved))

    assert refused["status"] == "error"
    assert (
        f"'Call mom' for Monday, 2099-01-05 08:00 (UTC+05:30) (ID {old.schedule_id})"
        in (refused["reason"])
    )
    assert "call cancel_schedule with that ID, and then create_schedule again" in refused["reason"]
    assert [schedule.schedule_id for schedule in scheduler.list_schedules()] == [old.schedule_id]

    _call(scheduler, "cancel_schedule", schedule_id=old.schedule_id)
    assert json.loads(_call(scheduler, "create_schedule", **moved))["status"] == "scheduled"


def test_a_second_reminder_needs_a_name_of_its_own(scheduler: Scheduler) -> None:
    pill = {"name": "Pill", "task": "Say it.", "kind": "cron"}
    _call(scheduler, "create_schedule", **pill, cron="0 8 * * *")

    refused = json.loads(_call(scheduler, "create_schedule", **pill, cron="0 20 * * *"))
    evening = {**pill, "name": "Pill in the evening", "cron": "0 20 * * *"}

    assert "For a second one, give it another name" in refused["reason"]
    assert json.loads(_call(scheduler, "create_schedule", **evening))["status"] == "scheduled"
    assert len(scheduler.list_schedules()) == 2


def test_the_name_of_a_paused_or_finished_schedule_can_be_used_again(scheduler: Scheduler) -> None:
    asked = {"name": "stretch", "task": "Say it.", "kind": "interval", "interval_seconds": 60}
    _call(scheduler, "create_schedule", **asked)
    [first] = scheduler.list_schedules()
    scheduler.set_enabled(first.schedule_id, enabled=False)

    assert json.loads(_call(scheduler, "create_schedule", **asked))["status"] == "scheduled"
