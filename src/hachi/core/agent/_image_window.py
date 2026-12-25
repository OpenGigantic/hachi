"""Rolling visual-frame eviction for multi-turn multimodal agent loops.

Keeps only the most recent ``keep_latest`` image blocks when building the
outgoing LLM request, replacing older image blocks with a short text marker
while leaving persisted conversation history untouched.
"""

from __future__ import annotations

from typing import Any

from hachi.core.llm import Message

_IMAGE_BLOCK_TYPES = frozenset({"image", "image_url"})
_OMITTED_MARKER = "[earlier visual frame omitted to save context]"


def _is_image_block(block: object) -> bool:
    return isinstance(block, dict) and block.get("type") in _IMAGE_BLOCK_TYPES


def _count_images_in_content(content: object) -> int:
    if not isinstance(content, list):
        return 0
    total = 0
    for block in content:
        if _is_image_block(block):
            total += 1
        elif isinstance(block, dict) and block.get("type") == "tool_result":
            nested = block.get("content")
            if isinstance(nested, list):
                total += sum(1 for item in nested if _is_image_block(item))
    return total


def _replace_older_images(
    blocks: list[dict[str, Any]],
    *,
    drop_remaining: list[int],
) -> list[dict[str, Any]]:
    updated: list[dict[str, Any]] = []
    for block in blocks:
        if _is_image_block(block):
            if drop_remaining[0] > 0:
                drop_remaining[0] -= 1
                updated.append({"type": "text", "text": _OMITTED_MARKER})
            else:
                updated.append(block)
            continue
        if block.get("type") == "tool_result" and isinstance(block.get("content"), list):
            nested_out: list[dict[str, Any]] = []
            changed = False
            for item in block["content"]:
                if _is_image_block(item) and drop_remaining[0] > 0:
                    drop_remaining[0] -= 1
                    nested_out.append({"type": "text", "text": _OMITTED_MARKER})
                    changed = True
                else:
                    nested_out.append(item)
            updated.append({**block, "content": nested_out} if changed else block)
            continue
        updated.append(block)
    return updated


def evict_stale_image_blocks(
    messages: list[Message],
    *,
    keep_latest: int = 2,
) -> list[Message]:
    """Return a shallow message list keeping at most ``keep_latest`` image blocks.

    When total image blocks across ``messages`` do not exceed ``keep_latest``,
    the original list is returned directly with zero copying.
    """
    if keep_latest < 0:
        raise ValueError("keep_latest must be >= 0")

    total_images = sum(_count_images_in_content(msg.content) for msg in messages)
    if total_images <= keep_latest:
        return messages

    drop_remaining = [total_images - keep_latest]
    result: list[Message] = []
    for msg in messages:
        if drop_remaining[0] <= 0 or not isinstance(msg.content, list):
            result.append(msg)
            continue
        if _count_images_in_content(msg.content) == 0:
            result.append(msg)
            continue
        new_content = _replace_older_images(msg.content, drop_remaining=drop_remaining)
        result.append(Message(role=msg.role, content=new_content))
    return result
