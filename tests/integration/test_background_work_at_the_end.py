"""BB-583, BB-584, and BB-589: what Hachi does with its background work when it stops.

Each turn puts a search for lasting facts on the queue, which is a paid call to the model. The
workers of all sessions share the queue. Only the model is fake.
"""

from __future__ import annotations

import asyncio
import logging
import signal
import threading
import time
from collections.abc import Callable, Iterator
from concurrent.futures import ThreadPoolExecutor
from functools import partial

import pytest
from textual.app import App

from hachi.cli.launch import _launch_cockpit
from hachi.core.config import get_hachi_paths
from hachi.jobs.scheduler import Scheduler, ScheduleStore
from hachi.tui.cockpit.composer import Composer
from tests.integration.gateway_restarts import Gateway, run_gateway, sql
from tests.integration.model_server import SECRET, ModelServer, configure


@pytest.fixture
def model(decoy: ModelServer, chosen: ModelServer) -> Iterator[ModelServer]:
    """The model server of the settings."""
    configure(chosen, "openai-compatible", "own-model")
    yield chosen


def _wait_until(is_true: Callable[[], object], what: str) -> None:
    deadline = time.monotonic() + 30
    while not is_true():
        assert time.monotonic() < deadline, what
        time.sleep(0.02)


def _searches(model: ModelServer) -> list[str]:
    """Return the calls that look for facts."""
    return [r["body"] for r in model.requests if "extract_memory_nodes" in r["body"]]


def _is_searched(model: ModelServer, name: str) -> bool:
    return any(f"{name} deploys" in body for body in _searches(model))


def _workers() -> list[threading.Thread]:
    return [thread for thread in threading.enumerate() if thread.name == "hachi-job-worker"]


def _saved_facts() -> list[str]:
    files = [p for p in get_hachi_paths().memory_dir.rglob("*.og") if "journal" not in p.parts]
    return [text for file in files if SECRET in (text := file.read_text(encoding="utf-8"))]


def _start_a_scheduled_run(gateway: Gateway) -> None:
    schedules = Scheduler(ScheduleStore(get_hachi_paths().schedules_file))
    schedule = schedules.add(
        name="report", task="Write the report.", kind="interval", interval_seconds=86_400
    )
    gateway.http.post(f"/schedules/{schedule.schedule_id}/run-now").raise_for_status()


def test_no_search_for_facts_starts_after_the_stop(model: ModelServer) -> None:
    """BB-583: while one session ended, the workers of the others took the facts of the rest."""
    may_answer = threading.Event()
    model.before_facts = lambda: may_answer.wait(timeout=30)  # type: ignore[assignment]
    with run_gateway() as gateway, ThreadPoolExecutor() as clients:
        try:
            gateway.say(gateway.open_session(), "Linus deploys on Thursdays.")
            _wait_until(lambda: _searches(model), "the first search never started")
            sessions = [gateway.open_session() for _ in range(3)]
            model.during_answer = lambda: may_answer.wait(timeout=30)  # type: ignore[assignment]
            turns = [
                clients.submit(gateway.post, session_id, f"{name} deploys on Thursdays.")
                for name, session_id in zip(("Ada", "Grace"), sessions, strict=False)
            ]
            _start_a_scheduled_run(gateway)
            _wait_until(lambda: len(model.chats) == 4, "not every answer started")

            gateway.runtime.shutdown()

            outcomes = [turn.result(timeout=20).json()["outcome"] for turn in turns]
            searches = _searches(model)
        finally:
            may_answer.set()
    assert outcomes == ["cancelled", "cancelled"]
    assert len(searches) == 1
    _wait_until(lambda: not _workers(), "a worker still looks for jobs")
    assert _searches(model) == searches

    with run_gateway() as gateway:
        gateway.open_session()
        # The search that the stop interrupted runs again too, so a number of searches isn't enough.
        for name in ("Ada", "Grace"):
            _wait_until(partial(_is_searched, model, name), f"nobody looked for facts about {name}")
        _wait_until(_saved_facts, "no fact was saved")


def test_a_turn_that_a_person_stops_still_gives_its_facts(model: ModelServer) -> None:
    may_answer = threading.Event()
    model.during_answer = lambda: may_answer.wait(timeout=30)  # type: ignore[assignment]
    with run_gateway() as gateway, ThreadPoolExecutor() as clients:
        try:
            session_id = gateway.open_session()
            turn = clients.submit(gateway.post, session_id, "Ada deploys on Thursdays.")
            _wait_until(lambda: model.chats, "the answer never started")
            _wait_until(
                lambda: "text.stream.delta" in str(gateway.events(session_id)), "no text came"
            )
            gateway.http.post(f"/sessions/{session_id}/interrupt").raise_for_status()
            assert turn.result(timeout=20).json()["outcome"] == "cancelled"
            _wait_until(_saved_facts, "no fact was saved")
        finally:
            may_answer.set()


def test_sessions_with_background_calls_share_one_deadline(model: ModelServer) -> None:
    """BB-584: each one got two seconds after the one before it, and Docker kills after ten."""
    may_answer = threading.Event()
    model.before_facts = lambda: may_answer.wait(timeout=60)  # type: ignore[assignment]
    with run_gateway() as gateway:
        try:
            for number in range(6):
                gateway.say(gateway.open_session(), f"Person {number} deploys on Thursdays.")
            _wait_until(lambda: len(_searches(model)) == 6, "not every search started")

            begun = time.monotonic()
            gateway.runtime.shutdown()
            seconds = time.monotonic() - begun
        finally:
            may_answer.set()
    assert seconds < 6, f"the stop took {seconds:.1f} seconds"


@pytest.fixture
def _as_a_command() -> Iterator[None]:
    """Give the tests their signals and their log back after a command ran in this process."""
    numbers = [signal.SIGINT, signal.SIGTERM, getattr(signal, "SIGHUP", signal.SIGTERM)]
    before = {number: signal.getsignal(number) for number in numbers}
    log = logging.getLogger()
    handlers = list(log.handlers)
    yield
    for number, handler in before.items():
        signal.signal(number, handler)
    for added in set(log.handlers) - set(handlers):
        log.removeHandler(added)
        added.close()


@pytest.mark.usefixtures("_as_a_command")
@pytest.mark.parametrize("way", ["the key", "a signal"])
def test_leaving_the_full_screen_chat_starts_no_search_for_facts(
    model: ModelServer, monkeypatch: pytest.MonkeyPatch, way: str
) -> None:
    """BB-589: a search began between the stop of the answer and the end of the app."""
    may_answer, has_searched = threading.Event(), threading.Event()
    model.during_answer = lambda: may_answer.wait(timeout=30)  # type: ignore[assignment]
    model.before_facts = has_searched.set

    async def _use(app: App[None]) -> None:
        async with app.run_test(size=(100, 30)) as pilot:
            await pilot.pause()
            app.screen.query_one(Composer).value = "Ada deploys on Thursdays."
            await pilot.press("enter")
            await asyncio.to_thread(_wait_until, lambda: model.chats, "no answer started")
            if way == "the key":
                await pilot.press("ctrl+q")
            else:
                signal.raise_signal(signal.SIGTERM)
            await asyncio.to_thread(_wait_until, lambda: app._exit, "the app never closed")
        has_searched.wait(timeout=1.5)  # A slow terminal: a worker looks for jobs meanwhile.

    monkeypatch.setattr(App, "run", lambda app: asyncio.run(_use(app)))
    try:
        _launch_cockpit()
    finally:
        may_answer.set()

    assert _searches(model) == []
    [(answer,)] = sql("SELECT content FROM messages WHERE role = 'assistant'")
    assert str(answer).startswith("[CANCELLED]")
