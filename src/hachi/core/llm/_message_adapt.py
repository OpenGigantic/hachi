"""Helpers for model vision capability lookup and OpenAI-compatible message adaptation."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from hachi.core.llm._pictures import find_url

if TYPE_CHECKING:
    from collections.abc import Sequence

# prose: off
_SHOWN = "The picture from the tool result above:"
# prose: on


def model_supports_vision(model_id: str) -> bool:
    """Return True when *model_id* has ``Capability.VISION`` in the bundled registry."""
    if not model_id:
        return False
    from hachi.core.llm._routing.capability import Capability
    from hachi.core.llm._routing.descriptor import BUNDLED_MODEL_DEFAULTS

    return any(
        desc.id == model_id and Capability.VISION in desc.capabilities
        for desc in BUNDLED_MODEL_DEFAULTS
    )


def adapt_user_blocks(content: Sequence[dict[str, Any]]) -> list[dict[str, Any]]:
    """Adapt Anthropic-style user content blocks to OpenAI chat/completions messages.

    Tool results become ``role="tool"`` messages. These can hold only text, so the pictures
    of tools follow in the user message, after the results of all calls of the step (BB-774).
    A message with pictures has several parts, in the order of its blocks (BB-365).
    """
    adapted: list[dict[str, Any]] = []
    texts: list[str] = []
    parts: list[dict[str, Any]] = []
    from_tools: list[dict[str, Any]] = []
    for block in content:
        if block.get("type") == "tool_result":
            text, pictures = _split(block.get("content", ""))
            adapted.append({"role": "tool", "tool_call_id": block["tool_use_id"], "content": text})
            from_tools += pictures
        elif picture := _picture_part(block):
            parts.append(picture)
        elif block.get("type") == "text":
            texts.append(str(block.get("text", "")))
            parts.append(_text_part(texts[-1]))
    if from_tools:
        parts += [_text_part(_SHOWN), *from_tools]
    if len(parts) > len(texts):
        adapted.append({"role": "user", "content": parts})
    elif texts:
        adapted.append({"role": "user", "content": " ".join(texts)})
    return adapted


def _split(content: str | list[dict[str, Any]]) -> tuple[str, list[dict[str, Any]]]:
    """Return the text of a tool result, and a part of a message for each of its pictures."""
    if not isinstance(content, list):
        return str(content), []
    texts = [block.get("text", "") for block in content if block.get("type") == "text"]
    pictures = [part for block in content if (part := _picture_part(block))]
    return "\n".join(texts), pictures


def _text_part(text: str) -> dict[str, Any]:
    return {"type": "text", "text": text}


def _picture_part(block: dict[str, Any]) -> dict[str, Any] | None:
    """Return a picture in either format as OpenAI's part of a message, or None for text."""
    url = find_url(block)
    if not url:
        return None
    return {"type": "image_url", "image_url": {**block.get("image_url", {}), "url": url}}
