"""A turn that the model declined leaves nothing in the conversation (BB-650)."""

from __future__ import annotations

from unittest.mock import MagicMock

import pytest

from hachi.core.llm import LLMResponse, Message
from hachi.core.memory import MemoryManager

DECLINED = "How do padlocks open?"


@pytest.fixture
def memory() -> MemoryManager:
    client = MagicMock()
    client.generate.return_value = LLMResponse(content="It was about padlocks.")
    memory = MemoryManager(max_active_messages=8, llm_client=client)
    memory.signal_skill_switch("research")
    memory.add_message(Message(role="user", content="My name is Ada."))
    memory.add_message(Message(role="assistant", content="Hello, Ada."))
    return memory


def _all_text(memory: MemoryManager) -> str:
    return f"{memory.history} {memory.get_context_header()}"


def _use_a_tool(memory: MemoryManager, number: int) -> None:
    call = {"type": "tool_use", "id": f"t{number}", "name": "look", "input": {"for": "padlocks"}}
    result = {"type": "tool_result", "tool_use_id": f"t{number}", "content": "padlocks"}
    memory.add_message(Message(role="assistant", content=[call]))
    memory.add_message(Message(role="user", content=[result]))
    memory.prepare_for_turn()


def test_a_turn_that_changed_the_skill_leaves_nothing(memory: MemoryManager) -> None:
    memory.add_message(Message(role="user", content=DECLINED))
    memory.signal_skill_switch("coding")
    memory.prepare_for_turn()

    memory.drop_turn()

    assert "padlocks" not in _all_text(memory)
    assert "Hello, Ada." in _all_text(memory)


def test_a_turn_whose_steps_were_summed_up_leaves_nothing(memory: MemoryManager) -> None:
    memory.add_message(Message(role="user", content=DECLINED))
    for number in range(8):
        _use_a_tool(memory, number)
    assert "It was about padlocks." in _all_text(memory)

    memory.drop_turn()

    assert [message.content for message in memory.history] == ["My name is Ada.", "Hello, Ada."]


def test_the_next_question_follows_the_last_answer(memory: MemoryManager) -> None:
    memory.add_message(Message(role="user", content=DECLINED))
    memory.drop_turn()

    memory.add_message(Message(role="user", content="How are you?"))

    assert [message.role for message in memory.history] == ["user", "assistant", "user"]
