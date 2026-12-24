"""The message that takes the place of what a long conversation drops from its history."""

from __future__ import annotations

import json
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from hachi.core.llm import Message
from hachi.core.memory._history_window import count_opening, count_recent, count_tokens
from hachi.core.memory._open_questions import place_checkpoint
from hachi.core.security import truncate_guarded

if TYPE_CHECKING:
    from collections.abc import Iterator, Sequence

# prose: off
HEADER = "[CONTEXT CHECKPOINT — REFERENCE ONLY, DO NOT RESPOND TO THIS]"
CLEARED_RESULT = (
    "[Shortened to make room, after you read all of it. What you noted from it is right. Only the "
    "beginning is left here. If you need more of it, run the tool again.]"
)
NOTES_REQUEST = (
    "[To make room, the tool calls above and their results are removed after this reply. Write "
    "down now what you still need from them, such as each number or name you found so far. Your "
    "notes stay. Then go on with the task in the same reply.]"
)
_NOTED_START = "[Checkpoint of the task above."
_NOTED_HEADER = (
    _NOTED_START + " {} steps are finished. Their complete results were read and recorded as the "
    "findings below, so there is no need to repeat them. Go on from here.]"
)
_FINDINGS = "Findings from their results:"
_NOT_SUMMED_UP = "[The middle of this conversation, which was too long to load again.]"
# prose: on
_STEPS_HEADER = "What was said and done, shortened. You saw every result in full at the time:"
PREVIOUS_TASK_HEADER = "[System: Previous task context compacted]"
PLACEHOLDER = (
    "[Context compacted asynchronously. "
    "Permanent facts are being flushed to Long-Term Memory in the background.]"
)


@dataclass(frozen=True, slots=True)
class Detail:
    """How many characters stay of each text, tool input, and tool result."""

    text: int
    tool_input: int
    result: int


BRIEF = Detail(text=1_000, tool_input=200, result=300)
_NOTED_STEPS = Detail(text=4_000, tool_input=200, result=0)
FULL = Detail(text=2_000, tool_input=500, result=1_500)


def write_checkpoint(summary: str, steps: str) -> str:
    """Return the text of a checkpoint.

    Args:
        summary: What the model wrote about the dropped messages, or :data:`PLACEHOLDER`.
        steps: What :func:`list_steps` wrote about them.
    """
    return f"{HEADER}\n{summary}\n\n{steps}".rstrip()


def fill_placeholder(checkpoint: str, summary: str) -> str:
    """Return *checkpoint* with *summary* in the place of its placeholder."""
    return write_checkpoint(summary, checkpoint.partition(PLACEHOLDER)[2].strip())


def clear_result(content: str | list[dict[str, Any]]) -> str:
    """Return a remark that a tool result is shortened, and the beginning of the result."""
    return f"{CLEARED_RESULT}\n{_shorten_result(content, BRIEF.result)}".rstrip("\n")


def shorten_saved(messages: Sequence[Message], max_messages: int, max_tokens: int) -> list[Message]:
    """Return a saved conversation with as much of it as an open chat keeps.

    A long one keeps its beginning, its newest messages, and a list of what was said between
    them. A summary is missing, because the model would have to write it first.

    Args:
        messages: What the user and Hachi said to each other, oldest first.
        max_messages: The most messages that the history may have.
        max_tokens: The most tokens that it may take.
    """
    if len(messages) <= max_messages and count_tokens(messages) <= max_tokens:
        return list(messages)
    start = count_opening(messages, max_tokens)
    cut = max(start, len(messages) - count_recent(messages, max_messages, max_tokens))
    steps = list_steps(messages[start:cut], BRIEF, max_tokens // 2)
    if not steps:
        return list(messages)
    checkpoint = Message(role="user", content=write_checkpoint(_NOT_SUMMED_UP, steps))
    return place_checkpoint(messages[:start], checkpoint, messages[cut:])


def replace_noted_steps(history: Sequence[Message], limit: int) -> list[Message]:
    """Take the finished steps out of a history whose last reply holds notes about them.

    The notes move into the checkpoint. A model that sees its own claims without the results
    behind them often thinks that it made them up, takes them back, and starts again.

    Args:
        history: The conversation. It ends with the reply and the results of its tool calls.
        limit: The most characters for the list of the steps.

    Returns:
        What was said, then a checkpoint with the steps and the notes, then the last calls
        and their results.
    """
    *before, reply, results = history
    steps = [message for message in before if _is_step(message)]
    said = [message for message in before if not _is_step(message)]
    header = _NOTED_HEADER.format(sum(message.role == "assistant" for message in steps))
    done = list_steps(steps, _NOTED_STEPS, limit)
    notes = "\n".join(str(block["text"]) for block in _blocks(reply) if block["type"] == "text")
    text = f"{header}\n{done}\n\n{_FINDINGS}\n{notes}"
    checkpoint = steps[0].model_copy(update={"role": "user", "content": text})
    calls = [block for block in _blocks(reply) if block["type"] != "text"]
    return place_checkpoint(
        said, checkpoint, [reply.model_copy(update={"content": calls}), results]
    )


def _is_step(message: Message) -> bool:
    return any(block.get("type") in {"tool_use", "tool_result"} for block in _blocks(message))


def has_text(message: Message) -> bool:
    """Return whether *message* says anything beside its tool calls."""
    if isinstance(message.content, str):
        return bool(message.content.strip())
    return any(str(block.get("text", "")).strip() for block in message.content)


def has_tool_result(message: Message) -> bool:
    """Return whether *message* brings the results of the model's last tool calls."""
    return any(block.get("type") == "tool_result" for block in _blocks(message))


def ask_for_notes(message: Message) -> None:
    """Add :data:`NOTES_REQUEST` below the tool results of *message*."""
    message.content = [*_blocks(message), {"type": "text", "text": NOTES_REQUEST}]


def asks_for_notes(message: Message) -> bool:
    """Return whether *message* holds :data:`NOTES_REQUEST`."""
    return any(block.get("text") == NOTES_REQUEST for block in _blocks(message))


def _blocks(message: Message) -> list[dict[str, Any]]:
    return message.content if isinstance(message.content, list) else []


def is_cleared(content: object) -> bool:
    """Return whether *content* is what :func:`clear_result` returned."""
    return isinstance(content, str) and content.startswith(CLEARED_RESULT)


def list_steps(messages: Sequence[Message], detail: Detail, limit: int) -> str:
    """Write down what was said and done in *messages*, shortened by a rule.

    An outside text keeps the label that marks it as untrusted.

    Args:
        messages: The messages that leave the history, in order.
        detail: How much of each part to keep.
        limit: The most characters to return. The oldest steps are left out first.
    """
    steps = [step for step in _read_steps(messages, detail, limit) if step]
    kept: list[str] = []
    room = limit
    for step in reversed(steps):
        room -= len(step) + 1
        if room < 0:
            kept.append(f"[{len(steps) - len(kept)} earlier steps are left out]")
            break
        kept.append(step)
    return "\n".join([_STEPS_HEADER, *reversed(kept)]) if kept else ""


def _read_steps(messages: Sequence[Message], detail: Detail, limit: int) -> Iterator[str]:
    calls: dict[str, str] = {}
    for message in messages:
        if isinstance(message.content, str):
            yield _shorten_text(message.role, message.content, detail, limit)
            continue
        for block in message.content:
            kind = block.get("type")
            if kind == "text" and block.get("text") != NOTES_REQUEST:
                yield _shorten_text(message.role, str(block.get("text", "")), detail, limit)
            elif kind == "tool_use":
                tool_input = json.dumps(block.get("input", {}), ensure_ascii=False, default=str)
                name = f"{block.get('name', '?')}({tool_input[: detail.tool_input]})"
                calls[str(block.get("id"))] = name
            elif kind == "tool_result":
                call = calls.get(str(block.get("tool_use_id")), "a tool")
                result = _shorten_result(block.get("content", ""), detail.result)
                yield f"[TOOL] {call}" + (f" returned: {result}" if result else "")


def _shorten_text(role: str, text: str, detail: Detail, limit: int) -> str:
    for header in (HEADER, PREVIOUS_TASK_HEADER, _NOTED_START):
        if text.startswith(header):  # It already is short, and stands for many messages.
            return truncate_guarded(text.removeprefix(header).strip(), limit // 2)
    return f"[{role.upper()}] {truncate_guarded(text, detail.text)}" if text.strip() else ""


def _shorten_result(content: str | list[dict[str, Any]], size: int) -> str:
    if isinstance(content, list):  # A picture, with or without a text.
        texts = [str(block.get("text", "")) for block in content if block.get("type") == "text"]
        content = " ".join(texts)
    if not size:
        return ""
    return truncate_guarded(content.removeprefix(CLEARED_RESULT).lstrip("\n"), size, note="")
