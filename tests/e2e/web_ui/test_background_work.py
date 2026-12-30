"""Tasks that go on without you: waking, canceling, watching, and trying them again."""

from __future__ import annotations

import re
import threading
import uuid
from typing import TYPE_CHECKING, Any

import pytest
from playwright.sync_api import expect

from tests.e2e.web_ui.actions import (
    button,
    expect_toast,
    reply_with,
    send,
    start_chat,
    wait_for_reply,
    wait_until_stored,
)
from tests.e2e.web_ui.served import Answer

if TYPE_CHECKING:
    from collections.abc import Iterator

    from playwright.sync_api import Locator, Page

    from tests.e2e.web_ui.served import ServedWebUi

WAIT = {"name": "core_suspend_workflow", "input": {"reason": "It needs a yes."}}


@pytest.fixture(autouse=True)
def _leave_nothing_waiting(web_ui: ServedWebUi) -> Iterator[None]:
    yield
    with web_ui.api() as api:
        for run in web_ui.read("/runs")["runs"]:
            api.delete(f"/runs/{run['run_id']}")  # It is refused for one that ends just now.


def let_a_task_wait(page: Page, web_ui: ServedWebUi) -> str:
    """Let the model put a task off until someone says yes, and return the id of its run."""
    before = {run["run_id"] for run in web_ui.read("/runs")["runs"]}
    start_chat(page, web_ui)
    send(page, web_ui, "Book the trip once I agree", Answer(call=WAIT))
    expect(reply_with(page, "The task is waiting")).to_be_visible()
    wait_for_reply(page)
    [run] = [run for run in web_ui.read("/runs")["runs"] if run["run_id"] not in before]
    assert run["status"] == "waiting"
    return str(run["run_id"])


def status_of(run_id: str) -> Any:
    return lambda stored: next(r["status"] for r in stored["runs"] if r["run_id"] == run_id)


def go_to_work(page: Page, tab: str) -> None:
    page.get_by_role("navigation", name="Main").get_by_role("link", name="Work").click()
    page.get_by_role("tab", name=re.compile(f"^{tab}")).click()


def open_row(page: Page, title: str) -> Locator:
    page.get_by_role("button", name=re.compile(re.escape(title))).first.click()
    details = page.get_by_role("dialog", name=title)
    expect(details).to_be_visible()
    return details


def open_run(page: Page, run_id: str, tab: str = "Active") -> Locator:
    go_to_work(page, tab)
    return open_row(page, f"Run {run_id[:8]}")


def test_a_woken_task_goes_on_in_its_conversation(page: Page, web_ui: ServedWebUi) -> None:
    run_id = let_a_task_wait(page, web_ui)
    web_ui.answers[:] = [Answer("The trip is booked.")]

    button(open_run(page, run_id), "Wake run").click()

    expect_toast(page, "Waking durable run. Resuming in background")
    wait_until_stored(web_ui, "/runs", "completed", status_of(run_id))
    assert "Book the trip once I agree" in web_ui.model.last_chat["body"]
    page.get_by_role("tab", name=re.compile("^History")).click()
    row = page.get_by_role("button", name=re.compile(f"Run {run_id[:8]}"))
    # The list is read again every 6 seconds.
    expect(row).to_be_visible(timeout=15_000)
    page.get_by_role("navigation", name="Main").get_by_role("link", name="Home").click()
    expect(reply_with(page, "The trip is booked.")).to_be_visible()


def test_a_canceled_task_never_goes_on(page: Page, web_ui: ServedWebUi) -> None:
    run_id = let_a_task_wait(page, web_ui)
    chats = len(web_ui.model.chats)

    button(open_run(page, run_id), "Cancel run").click()

    expect_toast(page, "Run cancelled")
    wait_until_stored(web_ui, "/runs", "cancelled", status_of(run_id))
    details = open_run(page, run_id, "Needs attention")
    expect(details.get_by_text("cannot be woken or cancelled")).to_be_visible()
    expect(button(details, "Retry")).to_have_count(0)
    with web_ui.api() as api:
        assert api.post(f"/runs/{run_id}/wake").status_code == 409
    assert len(web_ui.model.chats) == chats


def test_canceling_a_task_that_runs_stops_it(page: Page, web_ui: ServedWebUi) -> None:
    run_id = let_a_task_wait(page, web_ui)
    end = threading.Event()
    web_ui.answers[:] = [Answer("Booking", end=end)]
    button(open_run(page, run_id), "Wake run").click()
    wait_until_stored(web_ui, "/runs", "running", status_of(run_id))

    details = open_run(page, run_id)
    button(details, "Cancel run").click()

    expect_toast(page, "Run cancelled")
    assert status_of(run_id)(web_ui.read("/runs")) == "cancelled"
    wait_until_stored(web_ui, "/jobs/active", [], lambda jobs: [j["label"] for j in jobs])
    end.set()


def test_a_task_that_ended_meanwhile_cannot_be_woken(page: Page, web_ui: ServedWebUi) -> None:
    run_id = let_a_task_wait(page, web_ui)
    details = open_run(page, run_id)
    with web_ui.api() as api:
        api.delete(f"/runs/{run_id}").raise_for_status()

    button(details, "Wake run").click()

    expect_toast(page, "Run is not in a waiting state, so it cannot wake")
    assert status_of(run_id)(web_ui.read("/runs")) == "cancelled"


def test_a_woken_task_can_be_watched(page: Page, web_ui: ServedWebUi) -> None:
    run_id = let_a_task_wait(page, web_ui)
    end = threading.Event()
    web_ui.answers[:] = [Answer("Booking", end=end)]
    button(open_run(page, run_id), "Wake run").click()
    wait_until_stored(web_ui, "/runs", "running", status_of(run_id))
    # The details keep what the row said when you opened them.
    title = f"Run {run_id[:8]}"
    row = page.get_by_role("button", name=re.compile(f"{title}.*working"))
    expect(row).to_be_visible(timeout=15_000)

    button(open_row(page, title), "Watch live").click()

    try:
        expect(page.get_by_text("Hachi is working")).to_be_visible()
        expect(page.get_by_text("Hachi is resting")).to_have_count(0)
    finally:
        end.set()


def test_a_sub_agent_is_watched_and_stopped(page: Page, web_ui: ServedWebUi) -> None:
    end = threading.Event()
    delegate = {"name": "delegate_task", "input": {"role": "researcher", "task": "Find a hotel"}}
    start_chat(page, web_ui)
    send(page, web_ui, "Plan the trip", Answer(call=delegate), Answer("Looking", end=end))
    wait_until_stored(
        web_ui,
        "/jobs/active",
        True,
        lambda jobs: "Delegated to researcher" in [job["label"] for job in jobs],
    )

    go_to_work(page, "Active")
    button(open_row(page, "Delegated to researcher"), "Watch live").click()

    expect(page.get_by_role("heading", name="Plan the trip")).to_be_visible()
    expect(page.get_by_text("Hachi is working")).to_be_visible()
    expect(page.get_by_text("The pack · 1 on it")).to_be_visible()
    expect(page.get_by_role("log", name="Run output")).to_contain_text("delegate_task")
    button(page, "Stop").click()

    expect_toast(page, "Stopped. Hachi is resting")
    expect(page.get_by_text("run ended")).to_be_visible()
    end.set()
    wait_until_stored(web_ui, "/jobs/active", [], lambda jobs: [j["label"] for j in jobs])
    button(page, "Back").click()
    expect(button(page, "Send message")).to_be_visible()


def test_a_failed_routine_is_tried_again(page: Page, web_ui: ServedWebUi) -> None:
    name = f"Report {uuid.uuid4().hex[:6]}"
    routine = {"name": name, "task": "Write the report", "kind": "cron", "cron": "0 8 * * *"}
    start_chat(page, web_ui)
    call = Answer(call={"name": "create_schedule", "input": routine})
    send(page, web_ui, "Write a report every day", call, Answer("It is set up."))
    expect(reply_with(page, "It is set up.")).to_be_visible()
    wait_for_reply(page)

    def runs_of(stored: dict[str, Any]) -> list[str]:
        [row] = [row for row in stored["schedules"] if row["name"] == name]
        return [run["outcome"] for run in row["runs"]]

    go_to_work(page, "Routines")
    web_ui.answers[:] = [Answer(status=400)]
    button(open_row(page, name), "Run now").click()
    wait_until_stored(web_ui, "/schedules", ["failed"], runs_of)

    go_to_work(page, "Needs attention")
    row = page.get_by_role("button", name=re.compile(name))
    expect(row).to_be_visible(timeout=15_000)
    details = open_row(page, name)
    expect(details.get_by_text("What went wrong")).to_be_visible()
    web_ui.answers[:] = [Answer("The report is written.")]
    button(details, "Retry").click()

    expect_toast(page, "Retrying. Hachi is working")
    wait_until_stored(web_ui, "/schedules", ["completed", "failed"], runs_of)
