"""Helpers for model vision capability lookup and OpenAI-compatible message adaptation."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any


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


def _adapt_tool_result(block: Mapping[str, Any]) -> dict[str, Any]:
    """Convert one Anthropic ``tool_result`` block into an OpenAI ``role='tool'`` message."""
    rc = block.get("content", "")
    if isinstance(rc, list):
        rc = "\n".join(b.get("text", "") for b in rc if b.get("type") == "text")
    return {
        "role": "tool",
        "tool_call_id": block["tool_use_id"],
        "content": str(rc),
    }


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

    Tool results become ``role="tool"`` messages. When image blocks (``image`` or
    ``image_url``) are present alongside text, emits a multipart ``role="user"``
    message so images are preserved instead of dropped (BB-365).
    """
    adapted: list[dict[str, Any]] = []
    parts: list[dict[str, Any]] = []
    has_image = False

    for block in content:
        btype = block.get("type", "")
        if btype == "tool_result":
            adapted.append(_adapt_tool_result(block))
        elif btype == "text":
            parts.append({"type": "text", "text": str(block.get("text", ""))})
        else:
            img_part = _adapt_image_part(block)
            if img_part is not None:
                parts.append(img_part)
                has_image = True

    if parts:
        user_content: Any = parts if has_image else " ".join(p["text"] for p in parts)
        adapted.append({"role": "user", "content": user_content})
    return adapted
