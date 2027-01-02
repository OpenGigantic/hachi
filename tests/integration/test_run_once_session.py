"""``hachi run --once --session ID`` goes on with a saved conversation."""

from __future__ import annotations

import sqlite3
import subprocess
import sys
from collections.abc import Callable

import pytest
from click.testing import Result
from typer.testing import CliRunner

from hachi.cli.main import app
from hachi.core.sessions import SessionStore
from tests.integration.gateway_restarts import COST_OF_A_TURN, World, first_run, sql

Run = Callable[..., Result]

_HOLD_A_CHAT = """
import sys
from hachi.core.sessions import SessionStore
store = SessionStore()
store.links.hold(sys.argv[1], 1)
print("open", flush=True)
sys.stdin.read()
"""


@pytest.fixture
def run_once(world: World) -> Run:
    """Return a function that runs one task with the real command."""
    return lambda task, *options: CliRunner().invoke(app, ["run", "--once", task, *options])


def test_a_run_adds_to_the_conversation_that_another_run_printed(
    run_once: Run, world: World
) -> None:
    first = run_once("one")
    run_once("another conversation")

    second = run_once("two", "--session", _id_from(first))

    assert (first.stdout, second.stdout) == ("RESULT one\n", "RESULT two\n")
    assert _id_from(second) == _id_from(first)
    assert world.model.user_texts() == ["one", "two"]
    assert _messages(_id_from(first)) == ["one", "RESULT one", "two", "RESULT two"]
    [(cost,)] = sql("SELECT total_cost_usd FROM sessions WHERE id = ?", _id_from(first))
    assert cost == pytest.approx(2 * COST_OF_A_TURN)


def test_both_ids_of_a_conversation_from_the_web_ui_work(run_once: Run, world: World) -> None:
    web = first_run("in the browser")
    for name in (web.saved, web.gateway):
        assert _id_from(run_once("two", "--session", name)) == web.saved
    assert world.model.user_texts() == ["in the browser", "two", "two"]


def test_an_unknown_or_closed_conversation_exits_2_and_asks_nothing(
    run_once: Run, world: World
) -> None:
    closed = _id_from(run_once("one"))
    sql("UPDATE sessions SET closed_at = '2026-01-01T00:00:00+00:00'")
    asked = len(world.model.requests)

    for name, reason in ((closed, "is closed"), ("unknown", "There is no conversation unknown.")):
        result = run_once("two", "--session", name)
        assert (result.exit_code, result.stdout) == (2, "")
        assert reason in result.stderr

    assert len(world.model.requests) == asked


def test_a_conversation_that_is_open_elsewhere_gets_no_message(run_once: Run) -> None:
    first = _id_from(run_once("one"))
    command = [sys.executable, "-c", _HOLD_A_CHAT, first]
    with subprocess.Popen(
        command, stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True
    ) as other:
        assert other.stdout is not None
        assert other.stdout.readline() == "open\n"
        result = run_once("two", "--session", first)
        other.kill()

    assert (result.exit_code, result.stdout) == (1, "")
    assert "is open in another Hachi. Stop that Hachi" in result.stderr
    assert _messages(first) == ["one", "RESULT one"]


def test_a_run_without_the_earlier_messages_asks_nothing(
    run_once: Run, world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    first = _id_from(run_once("one"))
    asked = len(world.model.requests)

    def _fail(*_args: object, **_options: object) -> None:
        raise sqlite3.OperationalError("disk I/O error")

    monkeypatch.setattr(SessionStore, "get_session_messages", _fail)
    result = run_once("two", "--session", first)

    assert (result.exit_code, result.stdout) == (1, "")
    assert f"The messages of the conversation {first} can't be read." in result.stderr
    assert len(world.model.requests) == asked


@pytest.mark.parametrize("options", [[], ["--once", "one", "--continue"], ["--resume"]])
def test_session_needs_a_task_and_no_other_choice(world: World, options: list[str]) -> None:
    result = CliRunner().invoke(app, ["run", "--session", "a", *options])

    assert result.exit_code == 2
    assert world.model.requests == []


def _id_from(result: Result) -> str:
    [line] = [line for line in result.stderr.splitlines() if line.startswith("Conversation: ")]
    return line.removeprefix("Conversation: ")


def _messages(saved_id: str) -> list[str]:
    rows = sql("SELECT content FROM messages WHERE session_id = ? ORDER BY id", saved_id)
    return [str(content) for (content,) in rows]
