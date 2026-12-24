"""How much of a saved conversation an agent starts with (BB-710)."""

from __future__ import annotations

from unittest.mock import MagicMock

import pytest

from hachi.core.llm import Message
from hachi.core.memory import MemoryManager

_RULE = "Always answer in Tamil."


def _conversation(questions: int, words: int = 1) -> list[Message]:
    said = [_RULE, *(f"question {number}" + " and so on" * words for number in range(questions))]
    return [
        message
        for text in said
        for message in (
            Message(role="user", content=text),
            Message(role="assistant", content=f"Answer to {text}"),
        )
    ]


@pytest.fixture
def client() -> MagicMock:
    return MagicMock()


def test_one_that_fits_comes_back_unchanged(client: MagicMock) -> None:
    memory = MemoryManager(llm_client=client)
    saved = _conversation(questions=99)

    assert memory.restore_conversation(saved) == 200
    assert memory.history == saved


@pytest.mark.parametrize(("questions", "words"), [(300, 1), (40, 1_000)])
def test_a_longer_one_is_shortened_without_a_call_to_the_model(
    client: MagicMock, questions: int, words: int
) -> None:
    memory = MemoryManager(llm_client=client)
    saved = _conversation(questions, words)

    memory.restore_conversation(saved)
    memory.add_message(Message(role="user", content="Please go on"))
    memory.prepare_for_turn()

    said = memory.history
    assert said[:2] == saved[:2]
    assert said[-3:-1] == saved[-2:]
    assert memory.estimate_token_count() < 24_000
    [checkpoint] = [str(m.content) for m in said if "CONTEXT CHECKPOINT" in str(m.content)]
    assert "[USER] question" in checkpoint
    client.generate.assert_not_called()


def test_no_two_messages_of_the_user_follow_each_other() -> None:
    memory = MemoryManager(max_active_messages=10)

    memory.restore_conversation(_conversation(questions=20))

    roles = [message.role for message in memory.history]
    assert all(first != second for first, second in zip(roles, roles[1:], strict=False))
