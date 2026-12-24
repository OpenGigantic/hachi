"""Keep a question that got no answer apart from the next one.

A failed call and an empty answer leave a question at the end of the history. The chat
templates of some local models refuse a request with two questions in a row (BB-647).
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from hachi.core.llm import Message

if TYPE_CHECKING:
    from collections.abc import Iterable, Sequence

_NO_ANSWER = "[This message got no answer.]"


def note_before(message: Message, history: Sequence[Message]) -> list[Message]:
    """Return the note to add to *history* before *message*, or nothing if it needs none."""
    if not (history and _is_question(message) and _is_question(history[-1])):
        return []
    return [Message(role="assistant", content=_NO_ANSWER)]


def separate_questions(messages: Iterable[Message]) -> list[Message]:
    """Return a conversation with a note after each question that is followed by another one."""
    separated: list[Message] = []
    for message in messages:
        separated += [*note_before(message, separated), message]
    return separated


def _is_question(message: Message) -> bool:
    """Return whether *message* is the user's, and not the result of a tool."""
    if message.role != "user":
        return False
    content = message.content
    return isinstance(content, str) or all(part.get("type") != "tool_result" for part in content)
