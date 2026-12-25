"""Lays out a request to Claude so that its prompt cache works from one turn to the next.

The cache holds what stands before a breakpoint, byte for byte, in the order tools, system
prompt, messages. The time and the recalled memory change with each turn, so they follow the
turn's question, and the next turn finds all that stands before them. In front of the messages,
they made each turn pay for the whole conversation again (BB-567).
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from hachi.core.llm._pictures import to_claude_content
from hachi.core.llm._tool_call_metadata import to_claude_tool_calls

if TYPE_CHECKING:
    from collections.abc import Sequence

    from hachi.core.llm._client import Message

_BREAKPOINT = {"cache_control": {"type": "ephemeral"}}
_MOST_BREAKPOINTS = 4  # Claude refuses a request with more.


def claude_prompt(
    messages: Sequence[Message],
    system_prompt: str | None,
    tools: list[dict[str, Any]] | None,
    dynamic_system: str | None,
) -> dict[str, Any]:
    """Return the ``messages``, ``system``, and ``tools`` of a request.

    Args:
        messages: The conversation. They stay as they are.
        system_prompt: The part of the system prompt that all turns share.
        tools: The tools that Claude can call.
        dynamic_system: The part of the system prompt that belongs to this turn.
    """
    sent = [message for message in messages if message.role != "system"]
    questions = _questions(sent)
    contents = [to_claude_tool_calls(to_claude_content(message.content)) for message in sent]
    marked = {len(sent) - 2, len(sent) - 1}
    if dynamic_system:
        # A new turn finds the conversation up to the last question. Claude looks only 20
        # blocks back from a breakpoint, so after a turn with many steps it needs one there.
        marked |= set([index for index in questions if index not in marked][-1:])
    marked = {index for index in marked if index >= 0}
    for index in marked:
        *before, last = _as_blocks(contents[index]) or [{}]
        contents[index] = [*before, {**last, **_BREAKPOINT}] if last else []

    system = [{"type": "text", "text": system_prompt, **_BREAKPOINT}] if system_prompt else []
    if dynamic_system and questions:
        note = f"<turn_context>\n{dynamic_system}\n</turn_context>"
        asked = _as_blocks(contents[questions[-1]])
        contents[questions[-1]] = [*asked, {"type": "text", "text": note}]
    elif dynamic_system:
        system.append({"type": "text", "text": dynamic_system})

    prompt: dict[str, Any] = {
        "messages": [
            {"role": message.role, "content": content}
            for message, content in zip(sent, contents, strict=True)
        ]
    }
    if system:
        prompt["system"] = system
    if tools:
        # The breakpoint after the system prompt covers the tools too.
        is_free = len(marked) + bool(system_prompt) < _MOST_BREAKPOINTS
        prompt["tools"] = [*tools[:-1], {**tools[-1], **_BREAKPOINT} if is_free else tools[-1]]
    return prompt


def count_to_last_question(messages: Sequence[Message]) -> int:
    """Return how many messages of a request a new turn finds in the cache.

    The text of the turn follows the last question, and the next turn doesn't repeat it.
    """
    questions = _questions(messages)
    return questions[-1] + 1 if questions else 0


def _questions(messages: Sequence[Message]) -> list[int]:
    """Return where the user's own messages are, which the results of tools aren't."""
    return [
        index
        for index, message in enumerate(messages)
        if message.role == "user"
        and not any(block.get("type") == "tool_result" for block in _as_blocks(message.content))
    ]


def _as_blocks(content: str | list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [{"type": "text", "text": content}] if isinstance(content, str) else list(content)
