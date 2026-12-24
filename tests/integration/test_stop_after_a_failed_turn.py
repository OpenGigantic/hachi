"""BB-588: a signal that comes just after a turn failed still ends the command."""

from __future__ import annotations

import signal
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta

import pytest
from click.testing import Result
from typer.testing import CliRunner

from hachi.cli.main import app
from hachi.core.config import get_hachi_paths
from hachi.gateway.orchestrator import AgentSession
from hachi.jobs.scheduler import Schedule, Scheduler, ScheduleStore
from tests.integration.gateway_restarts import World, sql

_INTERRUPTED = 130


@pytest.fixture(autouse=True)
def _a_signal_after_each_failed_turn(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> Iterator[None]:
    """The model refuses every call, and SIGTERM comes while the command handles that."""
    world.model.fails = True
    chat = AgentSession.chat

    def _chat(agent: AgentSession, user_input: str, *, surface: str = "") -> str:
        try:
            return chat(agent, user_input, surface=surface)
        except Exception:
            signal.raise_signal(signal.SIGTERM)
            raise

    monkeypatch.setattr(AgentSession, "chat", _chat)
    names = [signal.SIGINT, signal.SIGTERM]
    names += [signal.SIGHUP] if hasattr(signal, "SIGHUP") else []
    before = {name: signal.getsignal(name) for name in names}
    yield
    for name, handler in before.items():
        signal.signal(name, handler)


def _scheduler() -> Scheduler:
    return Scheduler(ScheduleStore(get_hachi_paths().schedules_file))


def _add(name: str) -> Schedule:
    past = datetime.now(UTC) - timedelta(hours=1)
    return _scheduler().add(
        name=name, task="Look at the sky.", kind="interval", interval_seconds=3_600, now=past
    )


def _hachi(*arguments: str) -> Result:
    return CliRunner().invoke(app, arguments)


def _assert_every_session_ended() -> None:
    assert None not in [ended for (ended,) in sql("SELECT ended_at FROM sessions")]


def test_the_line_chat_asks_for_no_other_message(monkeypatch: pytest.MonkeyPatch) -> None:
    """It showed the error, and waited for the next message as if nothing had happened."""
    asked: list[str] = []

    def _ask(question: str) -> str:
        asked.append(question)
        return "Look at the sky." if len(asked) == 1 else "exit"

    monkeypatch.setattr("hachi.cli.launch.Prompt.ask", _ask)

    ended = _hachi("run", "--repl")

    assert "Session interrupted" in ended.output
    assert len(asked) == 1
    _assert_every_session_ended()


def test_a_single_task_ends_as_an_interrupted_one() -> None:
    """It ended with the status of a failed task."""
    ended = _hachi("run", "Look at the sky.")

    assert ended.exit_code == _INTERRUPTED
    _assert_every_session_ended()


def test_no_other_schedule_starts() -> None:
    """The second schedule ran, and the command then ended as if nobody had stopped it."""
    first, second = _add("first"), _add("second")

    ended = _hachi("schedule", "run-due")

    assert ended.exit_code == _INTERRUPTED
    [run] = _scheduler().runs(first.schedule_id)
    assert run.outcome == "failed"
    assert _scheduler().runs(second.schedule_id) == []
    assert [due.name for due in _scheduler().due()] == ["first", "second"]
    _assert_every_session_ended()


def test_a_schedule_that_is_run_by_hand_ends_as_an_interrupted_one() -> None:
    schedule = _add("first")

    ended = _hachi("schedule", "run-now", schedule.schedule_id)

    assert ended.exit_code == _INTERRUPTED
    [run] = _scheduler().runs(schedule.schedule_id)
    assert run.outcome == "failed"
    _assert_every_session_ended()
