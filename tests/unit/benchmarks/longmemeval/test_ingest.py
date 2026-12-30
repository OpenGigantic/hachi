"""Tests that feed a small history through Hachi's real write path with a scripted model."""

from __future__ import annotations

import sqlite3
from contextlib import closing
from datetime import datetime
from pathlib import Path
from typing import Any

import pytest

from benchmarks.longmemeval.dataset import Exchange, Kind, Question, Session
from benchmarks.longmemeval.ingest import (
    _WRITE_HANDLERS,
    Home,
    ingest,
    require_home,
    store_messages,
    store_raw,
)
from benchmarks.longmemeval.model import CachedClient, ModelCallError, ReplyCache
from benchmarks.longmemeval.scoring import Source
from hachi.core.llm import BaseLLMClient, LLMResponse, Message, ToolCall


class _ScriptedExtractor(BaseLLMClient):
    """Stores one fact for each message that names a pet, as the extraction tool would."""

    model = "fake"

    def __init__(self, facts: dict[str, tuple[str, str]]) -> None:
        self._facts = facts

    def generate(
        self,
        messages: list[Message],
        system_prompt: str | None = None,
        tools: list[dict[str, Any]] | None = None,
        dynamic_system: str | None = None,
    ) -> LLMResponse:
        assert tools is not None
        prompt = str(messages[-1].content)
        nodes = [
            {"name": node_id, "role": "fact", "dense": text}
            for phrase, (node_id, text) in self._facts.items()
            if phrase in prompt
        ]
        call = ToolCall(id="1", name=tools[0]["name"], input={"nodes": nodes})
        return LLMResponse(content="", stop_reason="tool_use", tool_calls=[call])


class _BrokenModel(BaseLLMClient):
    model = "fake"

    def generate(
        self,
        messages: list[Message],
        system_prompt: str | None = None,
        tools: list[dict[str, Any]] | None = None,
        dynamic_system: str | None = None,
    ) -> LLMResponse:
        raise TimeoutError("no answer")


def _pet_question() -> Question:
    first = Session(
        "cats",
        datetime(2023, 5, 1, 9, 0),  # noqa: DTZ001 (the dataset has no time zone)
        (
            Exchange("Hello there.", "Hi."),
            Exchange("My cat is Miso.", "That is a lovely name.", is_evidence=True),
        ),
    )
    second = Session(
        "dogs",
        datetime(2023, 5, 8, 9, 0),  # noqa: DTZ001
        (
            Exchange("My cat is now called Tofu.", "Noted."),
            Exchange("My dog is Rex, and he is three.", "Good to know."),
        ),
    )
    return Question(
        id="q",
        kind=Kind.KNOWLEDGE_UPDATE,
        judge_type=Kind.KNOWLEDGE_UPDATE,
        text="What is my cat called?",
        date=datetime(2023, 6, 1),  # noqa: DTZ001
        answer="Tofu",
        evidence_sessions=frozenset({"cats", "dogs"}),
        sessions=(first, second),
    )


@pytest.fixture
def cache(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> ReplyCache:
    # Older versions check that a key is set before they call the model they were given.
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test")
    return ReplyCache(tmp_path / "replies.db")


def test_each_fact_is_credited_to_the_exchange_that_last_wrote_it(
    cache: ReplyCache, tmp_path: Path
) -> None:
    model = _ScriptedExtractor(
        {
            "cat is Miso": ("cat-name", "The user's cat is named Miso."),
            "now called Tofu": ("cat-name", "The user's cat is named Tofu."),
            "dog is Rex": ("dog-name", "The user's dog is named Rex."),
        }
    )
    home = Home(tmp_path / "home")

    report = ingest(_pet_question(), home, CachedClient(cache, lambda: model))

    facts = {item.text: item.source for item in report.items.values() if item.exchange is not None}
    assert facts == {
        "The user's cat is named Tofu.": Source("dogs", 0),
        "The user's dog is named Rex.": Source("dogs", 1),
    }
    episodes = [item for item in report.items.values() if item.exchange is None]
    assert {episode.session for episode in episodes} == {"cats", "dogs"}
    assert report.exchanges == 4
    assert report.overwritten == 1
    files = "\n".join(path.read_text("utf-8") for path in home.memory_dir.rglob("*.og"))
    assert "2023-05-08T09:00:01Z" in files


def test_extraction_knows_the_day_and_the_session_of_each_message(
    cache: ReplyCache, tmp_path: Path
) -> None:
    asked: list[str] = []

    class _Listening(_ScriptedExtractor):
        def generate(self, messages: list[Message], *args: Any, **kwargs: Any) -> LLMResponse:
            asked.append(str(messages[-1].content))
            return super().generate(messages, *args, **kwargs)

    model = _Listening({"dog is Rex": ("dog-name", "The user's dog is named Rex.")})
    home = Home(tmp_path / "home")

    ingest(_pet_question(), home, CachedClient(cache, lambda: model))

    [about_the_dog] = [prompt for prompt in asked if "dog is Rex" in prompt]
    assert "8 May 2023" in about_the_dog
    assert not any("Good to know." in prompt for prompt in asked)
    [dog] = [
        text for path in home.memory_dir.rglob("*.og") if "named Rex" in (text := path.read_text())
    ]
    with closing(sqlite3.connect(home.sessions_db)) as conn:
        [(session_id,)] = conn.execute(
            "SELECT id FROM sessions WHERE started_at LIKE '2023-05-08%'"
        ).fetchall()
    assert session_id in dog


def test_logged_sessions_carry_their_own_dates(cache: ReplyCache, tmp_path: Path) -> None:
    home = Home(tmp_path / "home")

    ingest(_pet_question(), home, CachedClient(cache, lambda: _ScriptedExtractor({})))

    with closing(sqlite3.connect(home.state_dir / "sessions.db")) as conn:
        rows = conn.execute("SELECT started_at FROM sessions ORDER BY started_at").fetchall()
    assert rows == [("2023-05-01T09:00:00",), ("2023-05-08T09:00:00",)]


def test_a_rerun_writes_the_same_memory(cache: ReplyCache, tmp_path: Path) -> None:
    model = _ScriptedExtractor({"dog is Rex": ("dog-name", "The user's dog is named Rex.")})

    first, second = (
        ingest(_pet_question(), Home(tmp_path / name), CachedClient(cache, lambda: model))
        for name in ("first", "second")
    )

    assert first.items == second.items


def test_raw_storage_keeps_every_exchange_whole(tmp_path: Path) -> None:
    home = Home(tmp_path / "home")

    report = store_raw(_pet_question(), home)

    exchanges = {i.source: i.text for i in report.items.values() if i.exchange is not None}
    assert len(exchanges) == report.exchanges == 4
    assert exchanges[Source("dogs", 1)] == (
        "User: My dog is Rex, and he is three.\nAssistant: Good to know."
    )
    assert {i.session for i in report.items.values() if i.exchange is None} == {"cats", "dogs"}
    files = "\n".join(path.read_text("utf-8") for path in home.memory_dir.rglob("*.og"))
    assert "2023-05-08T09:00:00Z" in files


def test_the_message_log_keeps_the_order_and_nothing_reaches_the_memory(tmp_path: Path) -> None:
    home = Home(tmp_path / "home")

    report = store_messages(_pet_question(), home)

    with closing(sqlite3.connect(home.state_dir / "sessions.db")) as conn:
        rows = conn.execute("SELECT timestamp, role, content FROM messages ORDER BY id").fetchall()
    assert rows[:3] == [
        ("2023-05-01T09:00:00", "user", "Hello there."),
        ("2023-05-01T09:01:00", "assistant", "Hi."),
        ("2023-05-01T09:02:00", "user", "My cat is Miso."),
    ]
    assert rows[4][0] == "2023-05-08T09:00:00"
    assert len(rows) == 2 * report.exchanges == 8
    assert not list(home.memory_dir.rglob("*.og"))


def test_a_failed_extraction_stops_the_run(cache: ReplyCache, tmp_path: Path) -> None:
    client = CachedClient(cache, _BrokenModel)

    with pytest.raises(ModelCallError, match="extraction failed: no answer"):
        ingest(_pet_question(), Home(tmp_path / "home"), client)


def test_extraction_that_hachi_skips_stops_the_run(
    cache: ReplyCache, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # A measured version can refuse the job, as older ones do when no key is set.
    monkeypatch.setitem(_WRITE_HANDLERS, "extract_fact", lambda **_job: "skipped:no_api_key")
    client = CachedClient(cache, lambda: _ScriptedExtractor({}))

    with pytest.raises(ModelCallError, match="skipped extraction: skipped:no_api_key"):
        ingest(_pet_question(), Home(tmp_path / "home"), client)


def test_a_home_that_hachi_would_not_use_is_refused(tmp_path: Path) -> None:
    with pytest.raises(RuntimeError, match="Hachi would use"):
        require_home(Home(tmp_path / "elsewhere"))
