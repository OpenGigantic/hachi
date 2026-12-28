"""What fact extraction asks the model for, and where the facts it returns are saved."""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

import pytest

from hachi.core.llm import BaseLLMClient, LLMResponse, Message, ToolCall
from hachi.core.memory import (
    FTS5MemoryProvider,
    MemoryIndex,
    MemoryWriter,
    extract_facts,
    file_snapshot,
)


class _FactModel(BaseLLMClient):
    """A model that returns the given facts, and keeps what it was asked."""

    model = "facts"

    def __init__(self, *facts: dict[str, Any]) -> None:
        nodes = [{"role": "preference", **f} if isinstance(f, dict) else f for f in facts]
        self.reply: dict[str, object] = {"nodes": nodes}
        self.asked = ""

    def generate(
        self,
        messages: list[Message],
        system_prompt: str | None = None,  # noqa: ARG002 (the interface's signature)
        tools: list[dict[str, Any]] | None = None,  # noqa: ARG002
        dynamic_system: str | None = None,  # noqa: ARG002
    ) -> LLMResponse:
        self.asked = str(messages[0].content)
        call = ToolCall(id="c1", name="extract_memory_nodes", input=self.reply)
        return LLMResponse(content="", stop_reason="tool_use", tool_calls=[call])


@pytest.fixture
def index(tmp_path: Path) -> MemoryIndex:
    return MemoryIndex(tmp_path / "memory", tmp_path / "index.db")


@pytest.fixture
def writer(tmp_path: Path, index: MemoryIndex) -> MemoryWriter:
    return MemoryWriter(tmp_path / "memory", graph_index=index)


def _learn(
    writer: MemoryWriter, *facts: dict[str, Any], typed: str = "A message that the user typed."
) -> _FactModel:
    model = _FactModel(*facts)
    extract_facts(
        typed,
        llm_client=model,
        memory_writer=writer,
        session_id="s1",
        said_on="2026-12-23",
    )
    return model


def _make_older(index: MemoryIndex) -> None:
    """Date every saved fact 2020."""
    for path in (index.db_path.parent / "memory").rglob("*.og"):
        text = re.sub(r"updated=\d{4}", "updated=2020", path.read_text("utf-8"))
        path.write_text(text, "utf-8")


def test_names_in_any_script_keep_their_facts_apart(
    writer: MemoryWriter, index: MemoryIndex
) -> None:
    """BB-1445: a name without Latin letters became "node", and facts overwrote each other."""
    _learn(writer, {"name": "मूंगफली-एलर्जी", "dense": "उपयोगकर्ता को मूंगफली से एलर्जी है।"})
    _learn(writer, {"name": "चाय", "dense": "उपयोगकर्ता को चाय पसंद है।"})
    _learn(writer, {"name": "住所", "dense": "ユーザーは大阪に住んでいます。"})

    saved = {row["content"] for row in index.read_file_nodes("profile", 10)}
    assert saved == {
        "उपयोगकर्ता को मूंगफली से एलर्जी है।",
        "उपयोगकर्ता को चाय पसंद है।",
        "ユーザーは大阪に住んでいます。",
    }


def test_a_short_sentence_in_another_script_is_read_and_saved(
    writer: MemoryWriter, index: MemoryIndex
) -> None:
    """BB-1445: the least length was counted in characters, as if each were a letter."""
    _learn(writer, {"name": "猫", "dense": "猫が二匹いる。"}, typed="猫が二匹いる")

    assert [row["content"] for row in index.read_file_nodes("profile", 10)] == ["猫が二匹いる。"]


def test_a_fact_without_a_project_is_not_filed_under_one(
    writer: MemoryWriter, tmp_path: Path
) -> None:
    _learn(writer, {"name": "backup", "role": "fact", "dense": "The backup runs on Sundays."})

    assert [path.name for path in (tmp_path / "memory").rglob("*.og")] == ["core_memory.og"]


def test_a_fact_in_an_odd_reply_is_saved(writer: MemoryWriter, index: MemoryIndex) -> None:
    """BB-1447: a node of another shape ended the job, and every other fact was lost."""
    odd: Any = "The user likes tea."
    fact = {"name": 7, "dense": "The user lives in Osaka.", "keywords": "home, city", "edges": None}

    _learn(writer, odd, fact)

    [saved] = index.search("Osaka")
    assert saved["raw_content"] == "The user lives in Osaka."
    assert index.search("city")


@pytest.mark.parametrize("nodes", [None, "nothing", {"name": "x"}, 3])
def test_a_reply_without_a_list_of_facts_saves_nothing(
    writer: MemoryWriter, index: MemoryIndex, nodes: object
) -> None:
    model = _FactModel()
    model.reply = {"nodes": nodes}

    status = extract_facts("I live in Osaka now.", llm_client=model, memory_writer=writer)

    assert status == "extracted_typed:0"


def test_a_list_of_facts_that_arrives_as_text_is_read(
    writer: MemoryWriter, index: MemoryIndex
) -> None:
    model = _FactModel()
    model.reply = {"nodes": '[{"name": "home", "role": "preference", "dense": "Lives in Osaka."}]'}

    extract_facts("I live in Osaka now.", llm_client=model, memory_writer=writer)

    assert [row["content"] for row in index.read_file_nodes("profile", 5)] == ["Lives in Osaka."]


def test_a_persons_facts_are_in_a_file_with_their_name(
    writer: MemoryWriter, tmp_path: Path
) -> None:
    """The file was named after the first word of the sentence, such as ``the.og``."""
    _learn(
        writer,
        {
            "name": "meera-job",
            "role": "person",
            "person": "Meera",
            "dense": "The user's sister Meera is a cardiologist.",
        },
        {"name": "ravi-diet", "role": "person", "person": "रवि", "dense": "रवि शाकाहारी है।"},
    )

    people = {path.stem for path in (tmp_path / "memory" / "people").iterdir()}
    assert people == {"meera", "रवि"}


def test_the_model_is_told_which_day_the_user_said_it(writer: MemoryWriter) -> None:
    """Without the day, "last month" was saved as it is, and meant another month later."""
    model = _learn(writer)

    assert "Wednesday, 23 December 2026" in model.asked


def test_who_the_user_is_stays_in_the_prompt_behind_newer_facts(
    writer: MemoryWriter, index: MemoryIndex
) -> None:
    """BB-1446: 25 newer facts pushed the user's home out of every prompt."""
    _learn(writer, {"name": "home", "dense": "The user lives in Osaka.", "always": True})
    _learn(
        writer,
        {
            "name": "anika",
            "role": "person",
            "person": "Anika",
            "dense": "The user's daughter Anika is allergic to peanuts.",
            "always": True,
        },
    )
    _make_older(index)
    _learn(writer, *({"name": f"n{n}", "dense": f"The user likes song {n}."} for n in range(40)))

    snapshot = file_snapshot(index)

    assert "The user lives in Osaka. (2020-" in snapshot
    assert "Anika is allergic to peanuts." in snapshot
    assert snapshot.count("The user likes song") == 23


def test_a_fact_that_is_always_shown_is_shown_once(
    writer: MemoryWriter, index: MemoryIndex
) -> None:
    job = {"name": "job", "role": "fact", "dense": "The user is a nurse.", "always": True}
    _learn(writer, job, {"name": "db", "role": "fact", "dense": "The backup runs on Sundays."})

    snapshot = file_snapshot(index)

    assert snapshot.count("The user is a nurse.") == 1
    assert re.search(r"The backup runs on Sundays\. \(\d{4}-\d\d-\d\d\)", snapshot)


def test_facts_about_the_user_leave_room_for_what_they_asked_to_save(
    writer: MemoryWriter, index: MemoryIndex
) -> None:
    provider = FTS5MemoryProvider()
    provider.attach_graph_index(index)
    provider.attach_memory_writer(writer)
    for n in range(12):
        provider.save_profile_fact("user", f"Requested fact {n}.", "preference")
    many = ({"name": f"n{n}", "dense": f"About the user {n}.", "always": True} for n in range(40))
    _learn(writer, *many)

    snapshot = file_snapshot(index)

    assert snapshot.count("Requested fact") == 12
    assert snapshot.count("About the user") == 13


def test_a_fact_that_is_said_again_counts_as_new(writer: MemoryWriter, index: MemoryIndex) -> None:
    _learn(writer, {"name": "editor", "dense": "The user writes code in VS Code."})
    _make_older(index)

    _learn(writer, {"name": "editor", "dense": "The user writes code in Zed."})

    [fact] = index.read_file_nodes("profile", 5)
    assert fact["content"] == "The user writes code in Zed."
    assert not fact["timestamp"].startswith("2020")
