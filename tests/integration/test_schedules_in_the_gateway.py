"""The gateway runs the schedules, whether or not a chat is open.

Each test starts the gateway as `hachi gateway` or `hachi serve` does. Only the model is
fake, and the runner looks for due schedules more often than every 30 seconds.
"""

from __future__ import annotations

import json
import threading
import time
from collections.abc import Callable, Iterator
from contextlib import closing, contextmanager
from datetime import UTC, datetime, timedelta
from functools import partialmethod
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock

import httpx
import pytest
from rich.console import Console

from hachi.cli.activity_log import ActivityLog
from hachi.cli.commands.gateway import _start_serve_gateway
from hachi.cli.gateway_runtime import _InProcessGatewayRuntime, set_active_runtime
from hachi.cli.gateway_server import _build_gateway_control_plane, _start_gateway_server
from hachi.core.config import get_hachi_paths
from hachi.core.runtime.state import RunState, RunStatus
from hachi.core.runtime.store import RunStateStore
from hachi.gateway.control_plane import GatewayHTTPServer
from hachi.jobs import Job, JobStatus
from hachi.jobs.scheduler import Schedule, Scheduler, ScheduleRunner, ScheduleStore
from tests.integration.gateway_restarts import CONNECT, COST_OF_A_TURN, TOKEN, World, set_tier, sql

_WAIT_SECONDS = 20.0


@pytest.fixture(autouse=True)
def _ticks_often(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("HACHI_GATEWAY_API_TOKEN", TOKEN)
    often = partialmethod(ScheduleRunner.__init__, tick_interval_seconds=0.05)
    monkeypatch.setattr(ScheduleRunner, "__init__", often)


@contextmanager
def _gateway() -> Iterator[httpx.Client]:
    """Run the gateway as `hachi gateway` does, and yield a client of it."""
    server, base_url, runtime = _start_gateway_server(attach_runtime=True)
    assert runtime is not None
    try:
        yield httpx.Client(
            base_url=base_url, headers={"Authorization": f"Bearer {TOKEN}"}, timeout=60
        )
    finally:
        runtime.shutdown()
        server.stop()
        set_active_runtime(None)


def _scheduler() -> Scheduler:
    """Return the schedules as another process, such as `hachi schedule`, opens them."""
    return Scheduler(ScheduleStore(get_hachi_paths().schedules_file))


def _add(task: str = "Write the report.", every: int | None = None) -> Schedule:
    """Add a schedule that is due now, once or every few seconds."""
    past = datetime.now(UTC) - timedelta(seconds=every or 1)
    if every is None:
        return _scheduler().add(name="report", task=task, kind="once", run_at=past.isoformat())
    return _scheduler().add(
        name="report", task=task, kind="interval", interval_seconds=every, now=past
    )


def _call(tool: str, **tool_input: object) -> str:
    return "CALL " + json.dumps({"name": tool, "input": tool_input})


def _wait_until(holds: Callable[[], object], what: str) -> None:
    deadline = time.monotonic() + _WAIT_SECONDS
    while not holds():
        assert time.monotonic() < deadline, f"gave up waiting until {what}"
        threading.Event().wait(0.02)


def _open_chat(http: httpx.Client) -> str:
    return str(http.post("/sessions", json=CONNECT).json()["session_id"])


def _schedules(http: httpx.Client) -> list[dict[str, Any]]:
    return list(http.get("/schedules").json()["schedules"])


def _wait_for_runs(http: httpx.Client, count: int = 1) -> list[dict[str, Any]]:
    """Return the runs of the only schedule, newest first, once *count* of them ended."""

    def _ended() -> list[dict[str, Any]]:
        [schedule] = _schedules(http)
        return [run for run in schedule["runs"] if run["outcome"] != "running"]

    _wait_until(lambda: len(_ended()) >= count, f"{count} runs ended")
    return _ended()


def _texts(messages: list[dict[str, Any]]) -> list[str]:
    return [str(message["content"]) for message in messages if message["role"] != "system"]


def test_a_schedule_runs_before_anyone_opens_a_chat(world: World) -> None:
    """BB-406: only the start of a chat started the schedules."""
    schedule = _add()

    with _gateway():
        _wait_until(lambda: _scheduler().get(schedule.schedule_id).run_count, "the job ran")  # type: ignore[union-attr]

    assert "Write the report." in world.model.user_texts()[-1]


def test_a_schedule_runs_in_hachi_serve_before_anyone_opens_a_chat(world: World) -> None:
    schedule = _add()
    server, _url, runtime, _token = _start_serve_gateway(
        "127.0.0.1", 0, None, ActivityLog(Console(quiet=True))
    )
    try:
        _wait_until(lambda: _scheduler().get(schedule.schedule_id).run_count, "the job ran")  # type: ignore[union-attr]
    finally:
        runtime.shutdown()
        server.stop()
        set_active_runtime(None)


@pytest.mark.parametrize("change", ["the first chat is deleted", "a switch is saved"])
def test_the_schedules_go_on_after(world: World, change: str) -> None:
    """BB-406: the runner stopped with the chat that had started it, until a restart."""
    schedule = _add(every=1)
    with _gateway() as http:
        first = _open_chat(http)
        _open_chat(http)
        _wait_until(lambda: _scheduler().get(schedule.schedule_id).run_count, "the job ran")  # type: ignore[union-attr]

        if change == "a switch is saved":
            saved = {"permissions": {"ask_before": {"network_egress": False}}}
            http.put("/config/permissions", json=saved).raise_for_status()
        else:
            http.delete(f"/sessions/{first}").raise_for_status()
        ran = _scheduler().get(schedule.schedule_id).run_count  # type: ignore[union-attr]

        _wait_until(
            lambda: _scheduler().get(schedule.schedule_id).run_count >= ran + 2,  # type: ignore[union-attr]
            f"the job ran twice after {change}",
        )


def test_a_run_has_no_other_history_and_a_conversation_of_its_own(world: World) -> None:
    """BB-407: a job ran in the chat that was opened first, and read what was said there."""
    with _gateway() as http:
        chat = _open_chat(http)
        said = http.post(f"/sessions/{chat}/messages", json={"prompt": "My cat is Miso."})
        said.raise_for_status()
        _add(every=1)
        latest, first = _wait_for_runs(http, 2)[:2]
        in_chat = http.get(f"/sessions/{chat}/messages").json()["messages"]
        in_runs = http.get(f"/sessions/{latest['session_id']}/messages").json()["messages"]
        listed = http.get("/sessions").json()

    jobs = [_texts(r) for r in world.model.requests if "Write the report." in str(r)]
    assert len(jobs) >= 2
    assert all(len(texts) == 1 for texts in jobs)
    assert not any("Miso" in texts[0] for texts in jobs)
    assert _texts(in_chat)[0] == "My cat is Miso."
    assert len(in_chat) == 2
    assert first["session_id"] == latest["session_id"]
    assert _texts(in_runs)[:3:2] == ["Write the report.", "Write the report."]
    assert '"report"' in json.dumps(listed)


def test_schedules_can_be_changed_before_anyone_opens_a_chat(world: World) -> None:
    """BB-406: the API answered "no active session"."""
    schedule = _add(every=3_600)
    _scheduler().mark_fired(schedule, datetime.now(UTC))
    url = f"/schedules/{schedule.schedule_id}"
    with _gateway() as http:
        assert http.post(f"{url}/run-now").json()["ok"]
        _wait_until(lambda: world.model.requests, "the job ran")
        assert http.put(f"{url}/enabled", json={"enabled": False}).json()["ok"]
        assert not _schedules(http)[0]["enabled"]
        assert http.delete(url).json()["ok"]
        assert _schedules(http) == []
        assert not http.post(f"{url}/run-now").json()["ok"]


def test_a_refused_action_is_recorded_with_the_setting_that_refused_it(
    world: World, tmp_path: Path
) -> None:
    """BB-410 and BB-411: the run counted as completed, and nothing said what to change."""
    set_tier("unrestricted", tmp_path)
    _add(_call("run_terminal_command", command=f"rm {tmp_path / 'a'}", cwd=str(tmp_path)))
    with _gateway() as http:
        _open_chat(http)  # A person who is in another chat isn't asked.
        started = time.monotonic()
        [run] = _wait_for_runs(http)
        failed = http.get("/jobs/failed").json()

    assert time.monotonic() - started < _WAIT_SECONDS
    assert run["outcome"] == "refused"
    assert "delete_files" in run["detail"]
    assert "settings.toml" in run["detail"]
    assert "[permissions.ask_before]" in run["detail"]
    assert failed[-1]["error"] == run["detail"]


def test_an_email_that_was_refused_is_recorded_too(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Tools that ask by themselves word their refusal in another way."""
    monkeypatch.setenv("GOOGLE_CLIENT_ID", "test-client.apps.googleusercontent.com")
    monkeypatch.setenv("HACHI_OAUTH_NONINTERACTIVE", "1")
    set_tier("unrestricted")
    _add(_call("google_send_email", to="a@example.com", subject="Hi", body="Hi"))
    with _gateway() as http:
        [run] = _wait_for_runs(http)

    assert run["outcome"] == "refused"
    assert run["detail"].startswith("google_send_email: ")
    assert "network_egress" in run["detail"]


def test_a_failed_run_is_recorded_with_its_error(world: World) -> None:
    """BB-410: the list of failed jobs had an empty error, and only with a chat open."""
    world.model.fails = True
    _add()
    with _gateway() as http:
        [run] = _wait_for_runs(http)
        [failed] = http.get("/jobs/failed").json()

    assert run["outcome"] == "failed"
    assert run["detail"]
    assert (failed["label"], failed["error"]) == ("report", run["detail"])
    assert run["session_id"] == sql("SELECT id FROM sessions")[0][0]
    assert run["cost_usd"] == 0


def test_a_run_that_reaches_a_cap_is_not_completed(world: World) -> None:
    world.set_limits("max_session_tokens = 10")
    _add()
    with _gateway() as http:
        [run] = _wait_for_runs(http)

    assert run["outcome"] == "limit"
    assert "limits.max_session_tokens" in run["detail"]
    assert world.model.requests == []


def test_each_run_has_the_whole_session_cap_and_the_conversation_adds_them_up(
    world: World,
) -> None:
    """The runs share a conversation, so its total would use up the cap for good."""
    world.set_limits(f"max_session_cost_usd = {40 * COST_OF_A_TURN}")
    schedule = _add(every=3_600)
    with _gateway() as http:
        _wait_for_runs(http)
        sql("UPDATE sessions SET total_cost_usd = 100, total_tokens = 9")
        for count in (2, 3):
            http.post(f"/schedules/{schedule.schedule_id}/run-now").raise_for_status()
            runs = _wait_for_runs(http, count)

    assert [run["outcome"] for run in runs] == ["completed"] * 3
    assert [run["cost_usd"] for run in runs] == pytest.approx([COST_OF_A_TURN] * 3)
    [(cost, tokens)] = sql("SELECT total_cost_usd, total_tokens FROM sessions")
    assert cost == pytest.approx(100 + 2 * COST_OF_A_TURN)
    assert tokens > 9
    [(spent_today,)] = sql("SELECT SUM(total_cost_usd) FROM daily_spend")
    assert spent_today == pytest.approx(3 * COST_OF_A_TURN)


def test_a_gateway_that_stops_ends_its_run_and_says_so(world: World) -> None:
    world.model.hold = threading.Event()
    schedule = _add(every=1)
    with _gateway() as http:
        _wait_until(lambda: world.model.requests, "the job ran")
        assert [job["label"] for job in http.get("/jobs/active").json()] == ["report"]
        stopped_at = time.monotonic()

    assert time.monotonic() - stopped_at < 10
    run = _scheduler().runs(schedule.schedule_id)[0]
    assert run.outcome == "interrupted"
    assert run.finished_at is not None


def test_deleting_a_schedule_stops_its_run(world: World) -> None:
    """Nothing else can stop a run, because its agent serves no chat."""
    world.model.hold = threading.Event()
    schedule = _add()
    with _gateway() as http:
        _wait_until(lambda: world.model.requests, "the job ran")
        assert http.delete(f"/schedules/{schedule.schedule_id}").json()["ok"]
        _wait_until(lambda: http.get("/jobs/active").json() == [], "the run stopped")

    assert _scheduler().list_schedules() == []


def test_run_now_leaves_the_open_chat_alone(world: World) -> None:
    """BB-407: "Run now" sent the task to the chat that was opened first."""
    schedule = _add(every=3_600)
    _scheduler().set_enabled(schedule.schedule_id, enabled=False)
    with _gateway() as http:
        chat = _open_chat(http)
        http.post(
            f"/sessions/{chat}/messages", json={"prompt": "My cat is called Miso."}
        ).raise_for_status()
        http.post(f"/schedules/{schedule.schedule_id}/run-now").raise_for_status()
        [run] = _wait_for_runs(http)
        said = _texts(http.get(f"/sessions/{chat}/messages").json()["messages"])

    assert run["outcome"] == "completed"
    assert not any("Write the report." in text for text in said)
    assert not any("Miso" in text for text in world.model.user_texts())


def test_a_run_after_its_conversation_was_deleted_gets_a_new_one(world: World) -> None:
    schedule = _add(every=3_600)
    with _gateway() as http:
        [first] = _wait_for_runs(http)
        http.delete(f"/sessions/{first['session_id']}").raise_for_status()
        http.post(f"/schedules/{schedule.schedule_id}/run-now").raise_for_status()
        latest = _wait_for_runs(http, 2)[0]
        messages = http.get(f"/sessions/{latest['session_id']}/messages").json()["messages"]

    assert latest["session_id"] != first["session_id"]
    assert _texts(messages)[0] == "Write the report."


def test_every_job_is_served_after_a_run_without_a_chat(world: World) -> None:
    """The run's agent takes its worker with it, and a wake must not wait for a chat."""
    runtime = _InProcessGatewayRuntime()
    plane = _build_gateway_control_plane(runtime=runtime, support=runtime)
    server = GatewayHTTPServer(plane, auth_token=TOKEN)
    server.start()
    schedule = _add(every=3_600)
    try:
        assert runtime.run_schedule_now(schedule.schedule_id)["ok"]
        _wait_until(lambda: _scheduler().runs(schedule.schedule_id), "the run was claimed")
        _wait_until(
            lambda: not runtime.active_jobs(lambda _: True) and world.model.requests,
            "the run ended",
        )
        queue = plane.resolve_wake_queue()
        assert queue is not None
        # The queue is shared, so the worker also gets what closed chats left there, and one
        # that has no handler for a job fails it for good.
        handlers = ("resume_run", "extract_fact", "generate_title", "auto_extract")
        jobs = [queue.enqueue(Job(job_id="", name=h, handler_name=h)) for h in handlers]

        ended = {JobStatus.COMPLETED, JobStatus.FAILED}
        _wait_until(lambda: {queue.get_job(job).status for job in jobs} <= ended, "they ran")
        assert {queue.get_job(job).status for job in jobs} == {JobStatus.COMPLETED}
    finally:
        runtime.shutdown()
        server.stop()


def test_a_run_does_not_take_a_resumed_task_for_a_crashed_one(world: World) -> None:
    """Each agent that started marked every durable run in progress as crashed."""
    settings = get_hachi_paths().global_config_toml
    durable = "\n[jobs]\ndurable_handlers = true\n"
    settings.write_text(settings.read_text(encoding="utf-8") + durable, encoding="utf-8")

    def _save(run_id: str) -> None:
        now = datetime.now(UTC).isoformat()
        run = RunState(run_id=run_id, session_id="s", status=RunStatus.RUNNING, updated_at=now)
        with closing(RunStateStore()) as store:
            store.upsert(run)

    _save("before the restart")
    with _gateway() as http:
        _open_chat(http)
        _save("in progress")
        _add()
        _wait_for_runs(http)
        with closing(RunStateStore()) as store:
            found = {run.run_id: run.status for run in store.list_all(limit=5)}

    assert found == {"before the restart": RunStatus.FAILED, "in progress": RunStatus.RUNNING}


def test_the_weekly_report_outlives_the_agent_that_started_it(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The first agent can be a run's, whose database closes when the run ends."""
    settings = get_hachi_paths().global_config_toml
    enabled = "\n[eval_reports]\nenabled = true\n"
    settings.write_text(settings.read_text(encoding="utf-8") + enabled, encoding="utf-8")
    start = MagicMock()
    monkeypatch.setattr("hachi.gateway.orchestrator._start_eval_report_scheduler", start)
    _add()
    with _gateway() as http:
        _wait_for_runs(http)

        [turn] = start.call_args.args[0].get_interactions(limit=5)

    assert turn["session_id"]


def test_an_open_chat_answers_after_a_run_ended(world: World) -> None:
    with _gateway() as http:
        chat = _open_chat(http)
        _add()
        _wait_for_runs(http)

        said = http.post(f"/sessions/{chat}/messages", json={"prompt": "Still there?"})

    assert "Still there?" in said.json()["response"]
