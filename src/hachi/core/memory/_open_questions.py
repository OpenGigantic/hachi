"""Keep two messages of the user apart that no answer separates.

A failed call and an empty answer leave a question at the end of the history, and a
checkpoint is a message of the user too. The chat templates of some local models refuse a
request with two such messages in a row (BB-647, BB-690).
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from hachi.core.llm import Message

if TYPE_CHECKING:
    from collections.abc import Iterable, Sequence

_NO_ANSWER = "[This message got no answer.]"
_BEFORE_CHECKPOINT = "[The next message sums up what happened then.]"
_AFTER_CHECKPOINT = "[I have read the summary.]"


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


def place_checkpoint(
    before: Sequence[Message], checkpoint: Message, after: Sequence[Message]
) -> list[Message]:
    """Return a conversation with *checkpoint* in the place of what was between two parts."""
    placed = list(before)
    if placed and _is_question(placed[-1]):
        placed.append(Message(role="assistant", content=_BEFORE_CHECKPOINT))
    placed.append(checkpoint)
    if after and _is_question(after[0]):
        placed.append(Message(role="assistant", content=_AFTER_CHECKPOINT))
    return placed + separate_questions(after)


def take_open_question(history: list[Message]) -> str:
    """Remove a question at the end of *history* and return its text, or "" if there is none."""
    if not (history and _is_question(history[-1]) and isinstance(history[-1].content, str)):
        return ""
    return str(history.pop().content)


def _is_question(message: Message) -> bool:
    """Return whether *message* is the user's, and not the result of a tool."""
    if message.role != "user":
        return False
    content = message.content
    return isinstance(content, str) or all(part.get("type") != "tool_result" for part in content)
