"""The agent's search in past conversations, by words and by date."""

from __future__ import annotations

import datetime
from collections.abc import Callable, Iterator
from pathlib import Path
from types import SimpleNamespace

import pytest

from hachi.core.agent import ToolRegistry
from hachi.core.llm import ToolCall
from hachi.core.security import UNTRUSTED_MARK
from hachi.core.sessions import SessionStore
from hachi.tools.memory_tools import register_session_tools

Say = Callable[..., None]


@pytest.fixture
def store(tmp_path: Path) -> Iterator[SessionStore]:
    opened = SessionStore(db_path=str(tmp_path / "sessions.db"))
    yield opened
    opened.shutdown()


@pytest.fixture
def say(store: SessionStore, monkeypatch: pytest.MonkeyPatch) -> Say:
    """Return a function that logs one conversation at noon on a day."""

    def _say(day: str, message: str, answer: str = "", *, tools: tuple[str, ...] = ()) -> None:
        noon = datetime.datetime.fromisoformat(f"{day}T12:00:00").astimezone(datetime.UTC)

        class _Clock(datetime.datetime):
            @classmethod
            def now(cls, tz: datetime.tzinfo | None = None) -> datetime.datetime:  # type: ignore[override]  # noqa: ARG003
                return noon

        clock = SimpleNamespace(datetime=_Clock, UTC=datetime.UTC, timedelta=datetime.timedelta)
        with monkeypatch.context() as patch:
            patch.setattr("hachi.core.sessions._store.datetime", clock)
            session = store.start_session()
            store.log_message(session, "user", message)
            store.log_message(session, "assistant", answer or "Noted.")
        store.turns.record_origin(session, surface="cli", tools=tools)

    return _say


@pytest.fixture
def search(store: SessionStore) -> Callable[..., str]:
    registry = ToolRegistry()
    register_session_tools(registry, store)

    def _search(**arguments: object) -> str:
        call = ToolCall(id="1", name="core_search_sessions", input=arguments)
        return str(registry.execute(call))

    return _search


def test_words_match_wherever_they_are_in_a_message(say: Say, search: Callable[..., str]) -> None:
    """BB-1443: the whole query had to be in a message word for word."""
    say("2026-10-28", "My sister Meera is a cardiologist, and her husband can't eat shellfish.")

    found = search(query="Meera's husband shellfish")

    assert "her husband can't eat shellfish" in found
    assert "2026-10-28" in found


def test_a_period_lists_what_was_said_in_it(say: Say, search: Callable[..., str]) -> None:
    """BB-1443: "what did we talk about at the end of October?" searched for "October"."""
    say("2026-10-21", "I lead a project called Kestrel.")
    say("2026-10-28", "Suggest two dinners without shellfish.")
    say("2026-10-31", "Which candy keeps longest?")
    say("2026-11-01", "Write a thank-you note.")

    found = search(since="2026-10-25", until="2026-10-31")

    assert "two dinners" in found
    assert "Which candy" in found
    assert "Kestrel" not in found
    assert "thank-you" not in found


@pytest.mark.parametrize(("limit", "shown"), [(4, 4), (5, 5), (6, 6), (50, 7)])
def test_a_long_period_shows_as_many_messages_as_were_asked_for(
    say: Say, search: Callable[..., str], limit: int, shown: int
) -> None:
    """BB-1444: 5 of 7 messages were asked for, and 4 were shown."""
    for day in range(1, 8):
        say(f"2026-10-0{day}", f"Message number {day}.")

    found = search(since="2026-10-01", until="2026-10-07", limit=limit)

    assert found.count("Message number") == shown
    assert f"{shown} of the 7 messages" in found
    assert ("higher limit" in found) == (shown < 7)


def test_words_and_a_period_narrow_each_other(say: Say, search: Callable[..., str]) -> None:
    say("2026-10-05", "What goes well with rice?")
    say("2026-11-20", "Is brown rice healthier?")

    found = search(query="rice", since="2026-11-01")

    assert "brown rice" in found
    assert "goes well" not in found


def test_a_period_without_the_words_lists_what_was_said_then(
    say: Say, search: Callable[..., str]
) -> None:
    say("2026-10-28", "Suggest two dinners without shellfish.")

    found = search(query="October", since="2026-10-20", until="2026-10-31")

    assert "two dinners" in found


def test_a_part_of_a_word_still_finds_the_message(say: Say, search: Callable[..., str]) -> None:
    say("2026-10-28", "Use the id ab12-xyzzy-9 for the export.")
    say("2026-10-29", "明日は大阪に行きます。")

    assert "ab12-xyzzy-9" in search(query="xyzz")
    assert "大阪に行きます" in search(query="大阪")


def test_an_answer_that_can_repeat_a_file_is_labeled(say: Say, search: Callable[..., str]) -> None:
    say(
        "2026-10-28",
        "What does team.md say?",
        "Priya's accountant is Boris Kline.",
        tools=("read_file",),
    )
    say("2026-10-29", "Who does our accounts?", "An accountant called Mona does.")

    before, _, outside = search(query="accountant").partition(UNTRUSTED_MARK)

    assert "Mona" in before
    assert "Boris" not in before
    assert "Boris" in outside


def test_nothing_found_says_so(say: Say, search: Callable[..., str]) -> None:
    say("2026-10-28", "Suggest two dinners.")

    assert "No past conversation" in search(query="zebra")
    assert "No past conversation" in search(since="2026-12-01")


@pytest.mark.parametrize(
    ("arguments", "problem"), [({}, "query"), ({"since": "end of October"}, "2026-10-31")]
)
def test_an_unusable_search_says_what_to_give(
    arguments: dict[str, str], problem: str, search: Callable[..., str]
) -> None:
    assert problem in search(**arguments)
