"""The message that takes the place of what a long conversation drops from its history."""

from __future__ import annotations

import json
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from hachi.core.security import truncate_guarded

if TYPE_CHECKING:
    from collections.abc import Iterator, Sequence

    from hachi.core.llm import Message

# prose: off
HEADER = "[CONTEXT CHECKPOINT — REFERENCE ONLY, DO NOT RESPOND TO THIS]"
CLEARED_RESULT = (
    "[tool result cleared to reclaim context — re-run the tool if you need this output again]"
)
# prose: on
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


BRIEF = Detail(text=500, tool_input=200, result=300)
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
    return "\n".join(reversed(kept))


def _read_steps(messages: Sequence[Message], detail: Detail, limit: int) -> Iterator[str]:
    calls: dict[str, str] = {}
    for message in messages:
        if isinstance(message.content, str):
            yield _shorten_text(message.role, message.content, detail, limit)
            continue
        for block in message.content:
            kind = block.get("type")
            if kind == "text":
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
    for header in (HEADER, PREVIOUS_TASK_HEADER):
        if text.startswith(header):  # It already is short, and stands for many messages.
            return truncate_guarded(text.removeprefix(header).strip(), limit // 2)
    return f"[{role.upper()}] {truncate_guarded(text, detail.text)}" if text.strip() else ""


def _shorten_result(content: str | list[dict[str, Any]], size: int) -> str:
    if isinstance(content, list):  # a picture, with or without a text
        texts = [str(block.get("text", "")) for block in content if block.get("type") == "text"]
        content = " ".join(texts) or "[not a text]"
    return "" if content == CLEARED_RESULT else truncate_guarded(content, size)
