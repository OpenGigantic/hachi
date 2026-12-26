"""Helpers for preserving provider-specific tool-call metadata (BB-241)."""

from __future__ import annotations

import json
import logging
import re
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from collections.abc import Mapping

    from hachi.core.llm._client import ToolCall

logger = logging.getLogger(__name__)

# How a server says that the model had finished, and that no limit or fault ended the answer.
_FINISHED = ("tool_calls", "function_call", "tool_use", "stop", "eos", "eos_token", "end_turn")


# What Claude refuses in the ID of a tool call. Other providers send IDs like functions.look:0.
_NOT_IN_CLAUDE_IDS = re.compile(r"[^a-zA-Z0-9_-]")


def extract_extra_content(raw: Mapping[str, Any]) -> dict[str, Any]:
    """Return provider-specific ``extra_content`` metadata from a raw wire object."""
    value = raw.get("extra_content")
    return dict(value) if isinstance(value, dict) and value else {}


def to_claude_tool_calls(content: str | list[dict[str, Any]]) -> str | list[dict[str, Any]]:
    """Return the content of a message with its tool calls and results as Claude accepts them.

    Another provider can have written them. Claude refuses a field that it doesn't know, and
    an ID with other characters than letters, digits, ``_``, and ``-`` (BB-1062).
    """
    if isinstance(content, str):
        return content
    blocks: list[dict[str, Any]] = []
    for block in content:
        key = {"tool_use": "id", "tool_result": "tool_use_id"}.get(block.get("type", ""))
        if key and key in block:
            known = {name: value for name, value in block.items() if name != "extra_content"}
            blocks.append({**known, key: _NOT_IN_CLAUDE_IDS.sub("_", str(block[key]))})
        else:
            blocks.append(block)
    return blocks


def build_openai_tool_call(block: Mapping[str, Any]) -> dict[str, Any]:
    """Convert an internal ``tool_use`` history block into an OpenAI wire tool call."""
    tool_call: dict[str, Any] = {
        "id": block["id"],
        "type": "function",
        "function": {
            "name": block["name"],
            "arguments": json.dumps(block.get("input", {})),
        },
    }
    extra = extract_extra_content(block)
    if extra:
        tool_call["extra_content"] = extra
    return tool_call


def merge_stream_tool_call_delta(
    tc_acc: dict[int, dict[str, Any]], tc_delta: Mapping[str, Any]
) -> None:
    """Accumulate one OpenAI-compatible streamed tool-call delta into ``tc_acc``."""
    fn = tc_delta.get("function")
    function = fn if isinstance(fn, dict) else {}
    call = _find_call(tc_acc, tc_delta, function)
    extra = extract_extra_content(tc_delta)
    if extra:
        call["extra_content"].update(extra)
    if tc_delta.get("id"):
        call["id"] = tc_delta["id"]
    if function.get("name"):
        call["name"] = function["name"]
    if arguments := function.get("arguments"):
        call["args"].append(arguments if isinstance(arguments, str) else json.dumps(arguments))


def _find_call(
    tc_acc: dict[int, dict[str, Any]], tc_delta: Mapping[str, Any], function: Mapping[str, Any]
) -> dict[str, Any]:
    """Return the call that a delta belongs to, which is new if there is none yet.

    Some servers leave out the number of each call, or give each one the same.
    """
    number = tc_delta.get("index")
    same = [call for call in tc_acc.values() if call["number"] == number]
    if same and not (function.get("name") and _is_next_call(same[-1], tc_delta, function)):
        return same[-1]
    call: dict[str, Any] = {
        "number": number,
        "id": "",
        "name": "",
        "args": [],
        "extra_content": {},
    }
    tc_acc[len(tc_acc)] = call
    return call


def _is_next_call(
    last: Mapping[str, Any], tc_delta: Mapping[str, Any], function: Mapping[str, Any]
) -> bool:
    """Return whether a delta with a name begins another call than *last*, of the same number."""
    has_ids = bool(last["id"] and tc_delta.get("id"))
    if not last["name"] or (has_ids and last["id"] == tc_delta["id"]):
        return False
    if function["name"] != last["name"]:
        return True
    arguments = "".join(last["args"])
    if arguments and not _is_complete(arguments):
        return False  # A server can repeat the name with each piece, or even a new id.
    return has_ids or bool(arguments and function.get("arguments"))


def _is_complete(arguments: str) -> bool:
    try:
        json.loads(arguments)
    except json.JSONDecodeError:
        return False
    return True


def read_arguments(
    name: str, arguments: object, finish_reason: object
) -> tuple[dict[str, Any], str | None]:
    """Return the arguments of a tool call, and what is wrong with them, or None.

    A server can leave them out for a tool that takes none. Arguments that can't be read must
    not look like that, because the tool would run without them (BB-54).

    Args:
        name: The tool, for the log.
        arguments: What the server sent, which is JSON in a string or already decoded.
        finish_reason: How the server says that the answer ended. If a limit or a fault ended
            it, missing arguments don't mean that there are none.
    """
    may_be_missing = finish_reason in _FINISHED
    if arguments in ("", None) and may_be_missing:
        return {}, None
    try:
        decoded = json.loads(arguments) if isinstance(arguments, str) else arguments
        if decoded is None and may_be_missing:
            return {}, None
        if isinstance(decoded, dict):
            return decoded, None
        problem = "they aren't an object"
    except json.JSONDecodeError as exc:
        problem = str(exc)
    logger.warning(
        "Malformed or truncated arguments of the tool %r (raw=%r): %s", name, arguments, problem
    )
    return {}, f"malformed/truncated tool-call argument JSON: {problem}"


def tool_use_history_block(tool_call: ToolCall) -> dict[str, Any]:
    """Serialize a ``ToolCall`` into an assistant ``tool_use`` history block."""
    block: dict[str, Any] = {
        "type": "tool_use",
        "id": tool_call.id,
        "name": tool_call.name,
        "input": tool_call.input,
    }
    if tool_call.extra_content:
        block["extra_content"] = dict(tool_call.extra_content)
    return block
