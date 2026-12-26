"""A background job belongs to the chat that it works for."""

from __future__ import annotations

import sqlite3
from collections.abc import Iterator
from contextlib import closing

import pytest

from hachi.core.config import get_hachi_paths
from tests.integration.gateway_restarts import Gateway, run_gateway
from tests.integration.model_server import ModelServer, configure
from tests.integration.test_background_spending import _finish_jobs

SECRET = "quixobalt"


@pytest.fixture
def gateway(
    decoy: ModelServer, chosen: ModelServer, monkeypatch: pytest.MonkeyPatch
) -> Iterator[Gateway]:
    """A gateway whose chats summarize what is older than the last few messages."""
    configure(chosen, "openai-compatible", "own-model")
    chosen.answer = f"I will remember {SECRET}."
    monkeypatch.setenv("HACHI_MAX_ACTIVE_TOKENS", "1500")
    with run_gateway() as running:
        yield running


def _jobs(gateway: Gateway, chat: str, after: int = 0) -> list[tuple[str, str]]:
    """Return the events about jobs in the stream of a chat, with the names of the jobs."""
    return [
        (str(event["event_type"]), str(event["payload"]["job_name"]))
        for event in gateway.events(chat, after)
        if str(event["event_type"]).startswith("job.")
    ]


def _talk(gateway: Gateway, chat: str, turns: int) -> None:
    for number in range(turns):
        gateway.say(chat, f"Message {number} of this chat. " + "It has many words. " * 60)
    _finish_jobs()


def test_a_chat_does_not_show_the_jobs_of_another_one(gateway: Gateway) -> None:
    busy, quiet = gateway.open_chats(2)
    _finish_jobs()
    seen = {chat: gateway.events(chat)[-1]["sequence"] for chat in (busy, quiet)}

    _talk(gateway, busy, turns=8)

    assert gateway.events(quiet, seen[quiet]) == []
    jobs = _jobs(gateway, busy, seen[busy])
    names = {"fact_extraction", "generate_structured_summary"}
    assert names <= {name for event, name in jobs if event == "job.started"}
    assert names <= {name for event, name in jobs if event == "job.completed"}


def test_the_job_queue_keeps_no_summary_of_a_chat(gateway: Gateway, chosen: ModelServer) -> None:
    chosen.answer = f"The user's locker word is {SECRET}."
    chat = gateway.open_session()
    _talk(gateway, chat, turns=8)
    assert ("job.completed", "generate_structured_summary") in _jobs(gateway, chat)

    results = _results_of("generate_structured_summary")
    gateway.http.delete(f"/sessions/{gateway.runtime._agents[chat]._session_id}").raise_for_status()

    assert set(results) == {None}
    assert _results_of("generate_structured_summary") == []


def _results_of(name: str) -> list[str | None]:
    """Return what the job queue saved about the finished jobs with a name."""
    with closing(sqlite3.connect(get_hachi_paths().state_dir / "jobs.db")) as conn:
        rows = conn.execute("SELECT result_output FROM jobs WHERE name = ?", (name,)).fetchall()
    return [row[0] for row in rows]
