"""Give each tool call of a reply an id of its own.

A result names its call by the id. Some OpenAI-compatible servers leave the id out, or send
the same one for every call (BB-54, BB-529).
"""

from __future__ import annotations

import uuid
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from hachi.core.llm._client import ToolCall


def new_tool_call_id() -> str:
    """Return an id that no other tool call has."""
    return f"call_{uuid.uuid4().hex}"


def with_own_ids(calls: list[ToolCall]) -> list[ToolCall]:
    """Return *calls*, with a new id for each call whose id an earlier one has."""
    first = {call.id: call for call in reversed(calls)}
    return [
        call if first[call.id] is call else call.model_copy(update={"id": new_tool_call_id()})
        for call in calls
    ]
