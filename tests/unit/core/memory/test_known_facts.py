"""A fact that a tool saved during the turn isn't saved again by the search for facts."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

import pytest

from hachi.core.llm import BaseLLMClient, LLMResponse, Message, ToolCall
from hachi.core.memory import FactSource
from hachi.core.runtime.forgetting import Stores, open_stores
from hachi.core.runtime.job_handlers import handle_extract_fact

if TYPE_CHECKING:
    from collections.abc import Iterator
    from pathlib import Path

    from hachi.core.memory import MemoryProvider

MESSAGE = "I live in Pune, India, and I'm allergic to nuts."


class _Model(BaseLLMClient):
    """A model that finds facts, and then says which of them a saved one covers."""

    model = "facts"

    def __init__(self, found: list[dict[str, Any]], covered: object = ()) -> None:
        self.found = [
            {"role": "preference", "name": f"found-{n}", **f} for n, f in enumerate(found)
        ]
        self.covered = covered
        self.asked: list[tuple[str, str]] = []

    def generate(
        self,
        messages: list[Message],
        system_prompt: str | None = None,
        tools: list[dict[str, Any]] | None = None,
        dynamic_system: str | None = None,  # noqa: ARG002 (the interface's signature)
    ) -> LLMResponse:
        assert tools is not None
        name = tools[0]["name"]
        self.asked.append((str(messages[0].content), str(system_prompt)))
        if name == "extract_memory_nodes":
            reply: dict[str, Any] = {"nodes": self.found}
        elif isinstance(self.covered, Exception):
            raise self.covered
        else:
            reply = {"covered": self.covered}
        return LLMResponse(tool_calls=[ToolCall(id="c1", name=name, input=reply)])


@pytest.fixture
def stores(isolated_hachi_home: Path) -> Iterator[Stores]:
    with open_stores() as opened:
        yield opened


@pytest.fixture
def memory(stores: Stores) -> MemoryProvider:
    return stores.memory


def _say(stores: Stores, *saved: str) -> FactSource:
    """Log a message whose turn saved some facts with a tool."""
    session_id = stores.sessions.start_session(model="m")
    stores.sessions.log_message(session_id, "user", MESSAGE)
    stores.sessions.log_message(session_id, "assistant", "Noted.")
    message_id = stores.sessions.turns.record_origin(session_id, surface="web", tools=[])
    assert message_id is not None
    said = FactSource(session_id, message_id)
    for fact in saved:
        stores.memory.add_fact_source(stores.memory.save_profile_fact("user", fact, "home"), said)
    return said


def _learn(said: FactSource, model: _Model) -> str:
    return handle_extract_fact(
        text=MESSAGE,
        session_id=said.session_id,
        message_id=said.message_id,
        _llm_client_factory=lambda: model,
    )


def _read(memory: MemoryProvider) -> list[str]:
    """Return what the memory page shows about the user, in alphabetical order."""
    [about_the_user] = [g for g in memory.read_listing().groups if g.id == "user_profile"]
    return sorted(fact.text for fact in about_the_user.facts)


def test_the_same_words_are_saved_once(stores: Stores, memory: MemoryProvider) -> None:
    """BB-916: "User lives in Pune" and "The user lives in Pune." were both in every chat."""
    said = _say(stores, "User lives in Pune")
    model = _Model([{"dense": "The user lives in Pune."}])

    _learn(said, model)

    assert _read(memory) == ["User lives in Pune"]
    assert len(model.asked) == 1  # The words are enough, so the model isn't asked again.


def test_other_words_for_a_saved_fact_are_not_saved(stores: Stores, memory: MemoryProvider) -> None:
    said = _say(stores, "User lives in Pune, India", "User has a nut allergy")
    found = [
        {"dense": "User's home is Pune."},
        {"dense": "User must avoid nuts."},
        {"dense": "User has a sister in Goa."},
    ]
    model = _Model(found, [{"new_note": 1, "saved_note": 1}, {"new_note": 2, "saved_note": 2}])

    _learn(said, model)

    kept = ["User has a nut allergy", "User has a sister in Goa.", "User lives in Pune, India"]
    assert _read(memory) == kept
    question = model.asked[1][0]
    assert "1. User lives in Pune, India\n2. User has a nut allergy" in question
    assert "3. User has a sister in Goa." in question


def test_the_saved_fact_gets_the_mark_and_the_keywords(
    stores: Stores, memory: MemoryProvider
) -> None:
    """Without them, a new chat would know less than before: the saved one has neither."""
    fact_id = memory.upsert("User has a nut allergy", "workspace_state")
    said = _say(stores)
    memory.add_fact_source(fact_id, said)
    found = {"dense": "User must avoid nuts.", "always": True, "keywords": ["food", "health"]}

    _learn(said, _Model([found], [{"new_note": 1, "saved_note": 1}]))

    assert _read(memory) == []  # It stays where the tool put it,
    assert "User has a nut allergy" in memory.read_memory_snapshot()  # but each chat has it.
    assert [each["id"] for each in memory.search("food", 5)] == [fact_id]


@pytest.mark.parametrize(
    ("saved", "found"),
    [
        ("User lives in Pune", "User lives in Pune, India."),
        ("User takes ramipril", "User takes 5 mg of ramipril."),
        ("User's daughter has a birthday in May", "User's daughter Mia has her birthday in May."),
    ],
)
def test_a_fact_with_another_name_or_number_is_saved_whatever_the_model_says(
    stores: Stores, memory: MemoryProvider, saved: str, found: str
) -> None:
    said = _say(stores, saved)

    _learn(said, _Model([{"dense": found}], [{"new_note": 1, "saved_note": 1}]))

    assert _read(memory) == sorted([saved, found])


def test_a_day_with_an_ending_is_no_other_number(stores: Stores, memory: MemoryProvider) -> None:
    said = _say(stores, "User has a sister named Lena born on March 3 and a son")
    found = {"dense": "Lena, the user's sister, has her birthday on March 3rd."}

    _learn(said, _Model([found], [{"new_note": 1, "saved_note": 1}]))

    assert _read(memory) == ["User has a sister named Lena born on March 3 and a son"]


def test_a_fact_about_somebody_else_does_not_cover_the_users(
    stores: Stores, memory: MemoryProvider
) -> None:
    said = _say(stores, "User's sister is allergic to nuts")

    _learn(said, _Model([{"dense": "User is allergic to nuts."}]))

    assert "User is allergic to nuts." in _read(memory)


@pytest.mark.parametrize(
    "answer",
    [
        ConnectionError("gone"),
        None,
        "1",
        [1],
        [{"new_note": 1}],
        [{"new_note": 0, "saved_note": 1}],
        [{"new_note": 2, "saved_note": 1}],
        [{"new_note": "1", "saved_note": "1"}],
    ],
    ids=str,
)
def test_an_answer_that_says_nothing_loses_no_fact(
    stores: Stores, memory: MemoryProvider, answer: object
) -> None:
    said = _say(stores, "User has a nut allergy")

    done = _learn(said, _Model([{"dense": "User must avoid nuts."}], answer))

    assert done == "extracted_typed:1"
    assert _read(memory) == ["User has a nut allergy", "User must avoid nuts."]


def test_only_facts_of_the_same_message_are_compared(
    stores: Stores, memory: MemoryProvider
) -> None:
    _say(stores, "User has a nut allergy")
    said = _say(stores)
    model = _Model([{"dense": "User must avoid nuts."}])

    _learn(said, model)

    assert len(model.asked) == 1
    assert "User has a nut allergy" not in "".join(model.asked[0])
