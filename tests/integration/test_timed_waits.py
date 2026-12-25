"""A task that waits for a time goes on by itself when the time has come (BB-685)."""

from __future__ import annotations

import json
import sqlite3
import threading
from collections.abc import Iterator
from contextlib import closing, contextmanager
from datetime import datetime, timedelta

import httpx
import pytest

from hachi.cli.gateway_runtime import _InProcessGatewayRuntime, set_active_runtime
from hachi.cli.gateway_server import _start_gateway_server
from hachi.core.config import get_hachi_paths
from hachi.core.runtime.state import RunStatus
from hachi.core.runtime.store import RunStateStore
from hachi.jobs import SQLiteJobQueue
from tests.integration.gateway_restarts import CONNECT, TOKEN, Gateway, World, run_gateway, sql

_WAIT_SECONDS = 20.0


@pytest.fixture
def gateway(world: World) -> Iterator[Gateway]:
    with run_gateway() as running:
        set_active_runtime(running.runtime)
        yield running
        set_active_runtime(None)


def test_a_task_that_waits_for_a_time_goes_on_then(world: World, gateway: Gateway) -> None:
    session = gateway.open_session()
    at = _suspend_for(gateway, session, seconds=1.5)
    assert _status() == RunStatus.WAITING

    _wait_until_done()

    assert datetime.now().astimezone() >= at
    assert at.isoformat() in world.model.user_texts()[-1]


def test_it_goes_on_after_a_restart_when_no_chat_is_open(world: World) -> None:
    with run_gateway() as gateway:
        _suspend_for(gateway, gateway.open_session(), seconds=1.5)

    with _start_hachi():
        _wait_until_done()

    assert len(world.model.requests) == 2


@pytest.mark.usefixtures("world")
def test_it_goes_on_when_the_agent_of_its_chat_has_ended(monkeypatch: pytest.MonkeyPatch) -> None:
    """The agent takes its worker with it, as after a scheduled run."""
    monkeypatch.setenv("HACHI_GATEWAY_MAX_SESSIONS", "1")
    with _start_hachi() as (runtime, http):
        session = http.post("/sessions", json=CONNECT).json()["session_id"]
        at = datetime.now().astimezone() + timedelta(seconds=1.5)
        call = {"name": "core_suspend_workflow", "input": _wait_until(at)}
        prompt = {"prompt": f"CALL {json.dumps(call)}"}
        http.post(f"/sessions/{session}/messages", json=prompt).raise_for_status()
        http.post("/sessions", json=CONNECT).raise_for_status()  # So the first chat rests.
        assert session not in runtime._agents

        _wait_until_done()


def test_a_task_that_was_woken_before_its_time_does_not_go_on_twice(
    world: World, gateway: Gateway
) -> None:
    _suspend_for(gateway, gateway.open_session(), seconds=2)
    [run] = gateway.http.get("/runs").json()["runs"]
    gateway.http.post(f"/runs/{run['run_id']}/wake").raise_for_status()
    _wait_until_done()

    threading.Event().wait(2.5)

    assert len(world.model.requests) == 2


def test_a_deleted_chat_leaves_no_job_for_its_time(world: World, gateway: Gateway) -> None:
    _suspend_for(gateway, gateway.open_session(), seconds=3_600)
    [run] = gateway.http.get("/runs").json()["runs"]
    queue = SQLiteJobQueue(recover=False)
    assert _wake_jobs(queue) == [run["session_id"]]

    gateway.http.delete(f"/sessions/{run['session_id']}").raise_for_status()

    assert _wake_jobs(queue) == []
    queue.shutdown()


def test_a_task_that_lost_its_job_goes_on_after_the_next_start(world: World) -> None:
    """BB-760: it waited forever, for example after a kill just before the job was saved."""
    with run_gateway() as gateway, _no_room_for("wakes"):
        _suspend_for(gateway, gateway.open_session(), seconds=1.5)
    assert _status() == RunStatus.WAITING

    with _start_hachi():
        _wait_until_done()

    assert len(world.model.requests) == 2


@pytest.mark.usefixtures("world")
def test_a_start_leaves_one_job_for_each_task() -> None:
    with run_gateway() as gateway:
        _suspend_for(gateway, gateway.open_session(), seconds=3_600)
        with _no_room_for("wakes"):
            _suspend_for(gateway, gateway.open_session(), seconds=3_600)

    for _ in range(2):
        with _start_hachi():
            pass

    queue = SQLiteJobQueue(recover=False)
    assert len(_wake_jobs(queue)) == len(set(_wake_jobs(queue))) == 2
    queue.shutdown()


@pytest.mark.parametrize("why", ["cut off", "saved by 0.4.0"])
def test_a_start_does_not_begin_a_task_that_nobody_expects(world: World, why: str) -> None:
    """An attempt that was cut off is never repeated by itself, and 0.4.0 never woke a task."""
    with run_gateway() as gateway, _no_room_for("wakes"):
        _suspend_for(gateway, gateway.open_session(), seconds=1)
    change = {"cut off": "detail = 'It was stopped.'", "saved by 0.4.0": "payload = '{}'"}[why]
    with closing(sqlite3.connect(get_hachi_paths().data_dir / "runs.db")) as runs:
        runs.execute(f"UPDATE runs SET {change}")  # noqa: S608 (one of the two texts above)
        runs.commit()

    with _start_hachi():
        threading.Event().wait(2)

    assert _status() == RunStatus.WAITING
    assert len(world.model.requests) == 1


@pytest.mark.parametrize(
    ("is_served", "otherwise"),
    [
        (True, ", or after its next start if it isn't running then."),
        (False, " if `hachi serve` is running then, or after its next start."),
    ],
)
def test_a_timed_task_says_that_it_goes_on_by_itself(
    gateway: Gateway, is_served: bool, otherwise: str
) -> None:
    """BB-762: it asked for a reply, and then the task was done twice."""
    set_active_runtime(gateway.runtime if is_served else None)
    session = gateway.open_session()
    answer = _suspend(gateway, session, "time")

    [run] = RunStateStore().waiting()
    assert run.wait is not None
    at = datetime.fromisoformat(run.wait.key)
    assert answer["notice"] == (
        "The task is waiting for something before it can go on. Remind me. Hachi goes on with "
        f"this task by itself on {at:%A}, {at.day} {at:%B %Y}, at {at:%H:%M}{otherwise}"
    )
    assert answer["notice"] in json.dumps(gateway.events(session), ensure_ascii=False)


def test_a_reply_to_a_timed_task_is_known_when_its_time_comes(
    world: World, gateway: Gateway
) -> None:
    """The model could send a report twice, once for the reply and once at the time."""
    session = gateway.open_session()
    _suspend_for(gateway, session, seconds=1.5)
    gateway.post(session, "continue").raise_for_status()
    _wait_until_done()

    assert world.model.user_texts()[-1].endswith(
        "Don't repeat what this conversation shows as done since the task began to wait."
    )


@pytest.mark.parametrize("wait_kind", ["user", "time"])
def test_a_task_that_was_not_saved_says_so(gateway: Gateway, wait_kind: str) -> None:
    """BB-761: only the log knew that the task was lost."""
    session = gateway.open_session()
    with _no_room_for("runs"):
        answer = _suspend(gateway, session, wait_kind)

    assert answer["outcome"] == "suspended"
    assert answer["notice"] == (
        "The task is waiting for something before it can go on. Remind me. "
        "Hachi couldn't save this task: database or disk is full. "
        "It won't go on by itself, so ask again later."
    )
    assert gateway.http.get("/runs").json() == {"runs": []}


def test_a_task_without_a_wake_says_when_it_goes_on(gateway: Gateway) -> None:
    session = gateway.open_session()
    with _no_room_for("wakes"):
        answer = _suspend(gateway, session, "time")

    assert answer["notice"].endswith(
        "Remind me. Hachi couldn't plan this task for its time: database or disk is full. "
        "It goes on only after the next start of Hachi, so ask again if that is too late."
    )
    assert _status() == RunStatus.WAITING


@pytest.mark.parametrize(
    ("wait", "saved_as"),
    [
        ({"wait_kind": "event", "wait_key": {"id": 1}}, ("event", '{"id": 1}')),
        ({"wait_kind": ["user"], "wait_key": "order"}, ("user", "order")),
    ],
)
def test_a_wait_with_an_odd_value_does_not_lose_the_turn(
    gateway: Gateway, wait: dict[str, object], saved_as: tuple[str, str]
) -> None:
    """BB-769: the answer was a 500, and your message was gone from the conversation."""
    call = {"name": "core_suspend_workflow", "input": {"reason": "Approve order 42", **wait}}
    session = gateway.open_session()

    prompt = f"CALL {json.dumps(call)}"
    gateway.post(session, prompt).raise_for_status()

    [run] = gateway.http.get("/runs").json()["runs"]
    assert (run["wait_kind"], run["wait_key"]) == saved_as
    texts = sql("SELECT content FROM messages ORDER BY id")
    assert texts == [(prompt,), ("[WORKFLOW SUSPENDED] Approve order 42",)]


def test_a_wait_with_a_number_for_a_text_is_refused_and_does_not_lose_the_turn(
    gateway: Gateway,
) -> None:
    """BB-769, BB-348: the model gets the refusal, and can send the call again."""
    wait = {"reason": "Approve order 42", "wait_kind": "user", "wait_key": 42}
    prompt = f"CALL {json.dumps({'name': 'core_suspend_workflow', 'input': wait})}"
    session = gateway.open_session()

    gateway.post(session, prompt).raise_for_status()

    assert gateway.http.get("/runs").json()["runs"] == []
    [question, answer] = sql("SELECT content FROM messages ORDER BY id")
    assert question == (prompt,)
    assert "'wait_key' must be string" in answer[0]


@pytest.mark.parametrize(
    "imitated",
    ["Hachi goes on with this task by itself on Friday.", "Hachi release notes"],
)
def test_the_reason_of_a_wait_is_not_taken_for_a_note_of_hachi(
    gateway: Gateway, imitated: str
) -> None:
    """The model's text looked like Hachi's own, and the advice to reply was missing."""
    wait = {"reason": f"I need your OK.\n\n[{imitated}]", "wait_kind": "user"}
    call = json.dumps({"name": "core_suspend_workflow", "input": wait})

    answer = gateway.post(gateway.open_session(), f"CALL {call}").json()

    assert f"I need your OK. [{imitated}]" in answer["notice"]
    assert answer["notice"].endswith("Reply 'continue' once that is done.")


def test_the_model_learns_that_a_time_is_unusable(world: World, gateway: Gateway) -> None:
    session = gateway.open_session()

    reply = gateway.call_tool(
        session, "core_suspend_workflow", reason="Later", wait_kind="time", wait_key="tomorrow"
    )

    assert "'tomorrow' is not an ISO-8601 time" in reply
    assert gateway.http.get("/runs").json() == {"runs": []}


def _suspend_for(gateway: Gateway, session: str, seconds: float) -> datetime:
    """Let the model suspend a task until a time, and return the time."""
    at = datetime.now().astimezone() + timedelta(seconds=seconds)
    gateway.call_tool(session, "core_suspend_workflow", **_wait_until(at))
    return at


def _suspend(gateway: Gateway, session: str, wait_kind: str) -> dict[str, str]:
    """Let the model suspend a task for an hour or for a person, and return the answer."""
    wait = _wait_until(datetime.now().astimezone() + timedelta(hours=1)) | {"wait_kind": wait_kind}
    call = json.dumps({"name": "core_suspend_workflow", "input": wait})
    answer: dict[str, str] = gateway.post(session, f"CALL {call}").json()
    return answer


@contextmanager
def _no_room_for(rows: str) -> Iterator[None]:
    """Refuse every new run, or every new job that wakes one, as a full disk does."""
    RunStateStore().close()  # So that both tables are there.
    SQLiteJobQueue(recover=False).shutdown()
    paths = get_hachi_paths()
    database, place = {
        "runs": (paths.data_dir / "runs.db", "runs"),
        "wakes": (paths.state_dir / "jobs.db", "jobs WHEN new.handler_name = 'resume_run'"),
    }[rows]
    refusal = "BEGIN SELECT RAISE(ABORT, 'database or disk is full'); END"
    with closing(sqlite3.connect(database)) as conn:
        conn.execute(f"CREATE TRIGGER full BEFORE INSERT ON {place} {refusal}")
        conn.commit()
        try:
            yield
        finally:
            conn.execute("DROP TRIGGER full")
            conn.commit()


def _wait_until(at: datetime) -> dict[str, str]:
    return {"reason": "Remind me", "wait_kind": "time", "wait_key": at.isoformat()}


def _wake_jobs(queue: SQLiteJobQueue) -> list[str | None]:
    """Return the chat of each job that carries on a task."""
    return [job.session_id for job in queue.get_recent_jobs() if job.handler_name == "resume_run"]


@contextmanager
def _start_hachi() -> Iterator[tuple[_InProcessGatewayRuntime, httpx.Client]]:
    """Start the gateway as `hachi gateway` does, without opening a chat."""
    with pytest.MonkeyPatch.context() as patch:
        patch.setenv("HACHI_GATEWAY_API_TOKEN", TOKEN)
        server, url, runtime = _start_gateway_server(attach_runtime=True)
    assert runtime is not None
    headers = {"Authorization": f"Bearer {TOKEN}"}
    try:
        with httpx.Client(base_url=url, headers=headers, timeout=60) as http:
            yield runtime, http
    finally:
        runtime.shutdown()
        server.stop()
        set_active_runtime(None)


def _status() -> RunStatus:
    with closing(RunStateStore()) as store:
        [run] = store.list_all()
        return run.status


def _wait_until_done() -> None:
    clock = threading.Event()
    for _ in range(int(_WAIT_SECONDS / 0.05)):
        if _status() == RunStatus.COMPLETED:
            return
        clock.wait(0.05)
    raise AssertionError(f"the task is still {_status()}")
