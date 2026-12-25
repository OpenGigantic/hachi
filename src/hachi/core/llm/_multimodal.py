"""Multimodal message adaptation and reasoning-effort options for OpenAI-compatible clients.

Keeps image pass-through and reasoning payload formatting isolated from
``_client.py`` so that module stays within its size budget while supporting
provider-agnostic :class:`~hachi.core.agent.ToolResultBlocks` screenshots.
"""

from __future__ import annotations

from typing import Any

_VALID_REASONING_EFFORTS = frozenset({"none", "minimal", "low", "medium", "high", "xhigh"})
_VISION_BLOCK_CHAR_ESTIMATE = 4000


def estimate_block_chars(block: dict[str, Any]) -> int:
    """Estimate character cost of one content block without inflating base64 images.

    A base64 JPEG payload is ~150k characters but costs ~1,000 vision tokens,
    so counting raw base64 characters would trigger false context compaction.
    """
    btype = block.get("type")
    if btype in {"image", "image_url"}:
        return _VISION_BLOCK_CHAR_ESTIMATE
    if btype == "tool_result" and isinstance(block.get("content"), list):
        return sum(
            estimate_block_chars(item) if isinstance(item, dict) else len(str(item))
            for item in block["content"]
        )
    return len(str(block))


def _to_openai_image_block(block: dict[str, Any]) -> dict[str, Any] | None:
    """Convert an Anthropic ``image`` or OpenAI ``image_url`` block to OpenAI format."""
    btype = block.get("type", "")
    if btype == "image_url":
        image_url = block.get("image_url")
        if isinstance(image_url, dict) and isinstance(image_url.get("url"), str):
            return {"type": "image_url", "image_url": dict(image_url)}
        return None
    if btype == "image":
        source = block.get("source")
        if isinstance(source, dict) and source.get("type") == "base64":
            media_type = str(source.get("media_type") or "image/jpeg")
            data = str(source.get("data") or "")
            if data:
                return {
                    "type": "image_url",
                    "image_url": {"url": f"data:{media_type};base64,{data}"},
                }
        return None
    return None


def _split_tool_result_content(
    raw_content: object,
) -> tuple[str, list[dict[str, Any]]]:
    """Separate text payload from image blocks inside one ``tool_result``."""
    if not isinstance(raw_content, list):
        return str(raw_content), []

    text_parts: list[str] = []
    images: list[dict[str, Any]] = []
    for item in raw_content:
        if not isinstance(item, dict):
            continue
        if item.get("type") == "text":
            text_parts.append(str(item.get("text", "")))
            continue
        converted = _to_openai_image_block(item)
        if converted is not None:
            images.append(converted)
    return "\n".join(text_parts), images


def adapt_user_blocks(blocks: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Adapt an Anthropic-style ``user`` block list into OpenAI chat messages.

    Tool results become individual ``role="tool"`` messages carrying text.
    Any ``image`` or ``image_url`` blocks inside ``tool_result`` or directly
    in the user message are preserved in a trailing multimodal ``role="user"``
    message so OpenAI-compatible servers that only accept string content on
    ``role="tool"`` still receive the pixels.
    """
    out: list[dict[str, Any]] = []
    trailing_parts: list[dict[str, Any]] = []
    plain_text: list[str] = []

    for block in blocks:
        btype = block.get("type", "")
        if btype == "tool_result":
            text_content, images = _split_tool_result_content(block.get("content", ""))
            out.append(
                {
                    "role": "tool",
                    "tool_call_id": block["tool_use_id"],
                    "content": text_content,
                }
            )
            trailing_parts.extend(images)
        elif btype == "text":
            text_val = str(block.get("text", ""))
            plain_text.append(text_val)
        else:
            converted = _to_openai_image_block(block)
            if converted is not None:
                trailing_parts.append(converted)

    if trailing_parts:
        user_content: list[dict[str, Any]] = []
        if plain_text:
            user_content.append({"type": "text", "text": " ".join(plain_text)})
        else:
            user_content.append(
                {"type": "text", "text": "Attached visual observation from the tool result above."}
            )
        user_content.extend(trailing_parts)
        out.append({"role": "user", "content": user_content})
    elif plain_text:
        out.append({"role": "user", "content": " ".join(plain_text)})

    return out


def apply_reasoning_options(
    payload: dict[str, Any],
    *,
    reasoning_effort: str | None = None,
    thinking: bool | None = None,
) -> None:
    """Attach optional reasoning-effort or thinking flags to an OpenAI payload."""
    if reasoning_effort is not None:
        normalized = reasoning_effort.strip().lower()
        if normalized not in _VALID_REASONING_EFFORTS:
            msg = (
                f"Unsupported reasoning_effort {reasoning_effort!r}; "
                f"expected one of {sorted(_VALID_REASONING_EFFORTS)}"
            )
            raise ValueError(msg)
        payload["reasoning_effort"] = normalized
        return
    if thinking is False:
        payload["chat_template_kwargs"] = {"thinking": False}
