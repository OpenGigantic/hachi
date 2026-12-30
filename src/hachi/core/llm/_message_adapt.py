"""Helpers for model vision capability lookup and OpenAI-compatible message adaptation."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any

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


def _anthropic_image_to_openai(block: Mapping[str, Any]) -> dict[str, Any] | None:
    """Convert an Anthropic base64 image block into an OpenAI ``image_url`` part."""
    source = block.get("source")
    if not isinstance(source, Mapping):
        return None
    if source.get("type") == "base64":
        media_type = str(source.get("media_type") or "image/png")
        data = str(source.get("data") or "")
        if data:
            return {"type": "image_url", "image_url": {"url": f"data:{media_type};base64,{data}"}}
    if source.get("type") == "url":
        url = str(source.get("url") or "")
        if url:
            return {"type": "image_url", "image_url": {"url": url}}
    return None


def _split_tool_result(block: Mapping[str, Any]) -> tuple[str, list[dict[str, Any]]]:
    """Return the text of a ``tool_result`` block and the image parts that it holds."""
    rc = block.get("content", "")
    if not isinstance(rc, list):
        return str(rc), []
    text = "\n".join(str(b.get("text", "")) for b in rc if b.get("type") == "text")
    pictures = [
        part for item in rc if isinstance(item, Mapping) and (part := _adapt_image_part(item))
    ]
    return text, pictures


def _adapt_image_part(block: Mapping[str, Any]) -> dict[str, Any] | None:
    """Convert an ``image`` or ``image_url`` block into an OpenAI ``image_url`` part."""
    btype = block.get("type", "")
    if btype == "image_url":
        image_url = block.get("image_url")
        if isinstance(image_url, Mapping) and image_url.get("url"):
            return {"type": "image_url", "image_url": dict(image_url)}
        return None
    if btype == "image":
        return _anthropic_image_to_openai(block)
    return None


def adapt_user_blocks(content: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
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
        btype = block.get("type", "")
        if btype == "tool_result":
            text, pictures = _split_tool_result(block)
            adapted.append({"role": "tool", "tool_call_id": block["tool_use_id"], "content": text})
            from_tools += pictures
        elif (picture := _adapt_image_part(block)) is not None:
            parts.append(picture)
        elif btype == "text":
            texts.append(str(block.get("text", "")))
            parts.append({"type": "text", "text": texts[-1]})

    if from_tools:
        parts.append({"type": "text", "text": _SHOWN})
        parts += from_tools
    if len(parts) > len(texts):
        adapted.append({"role": "user", "content": parts})
    elif texts:
        adapted.append({"role": "user", "content": " ".join(texts)})
    return adapted
