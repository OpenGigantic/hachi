"""Unit tests for rolling visual-frame eviction in multi-turn agent loops."""

from __future__ import annotations

import pytest

from hachi.core.agent._image_window import evict_stale_image_blocks
from hachi.core.llm import Message


def _img_tool_msg(tag: str) -> Message:
    return Message(
        role="user",
        content=[
            {
                "type": "tool_result",
                "tool_use_id": f"call_{tag}",
                "content": [
                    {"type": "text", "text": f"meta-{tag}"},
                    {
                        "type": "image",
                        "source": {
                            "type": "base64",
                            "media_type": "image/jpeg",
                            "data": f"DATA_{tag}",
                        },
                    },
                ],
            }
        ],
    )


class TestImageWindowEviction:
    """Verify older screenshots are compacted while the latest frames stay intact."""

    def test_fast_path_returns_original_list_when_within_budget(self) -> None:
        history = [Message(role="user", content="goal"), _img_tool_msg("1"), _img_tool_msg("2")]
        result = evict_stale_image_blocks(history, keep_latest=2)
        assert result is history

    def test_evicts_older_images_without_mutating_history(self) -> None:
        history = [
            Message(role="user", content="goal"),
            _img_tool_msg("1"),
            _img_tool_msg("2"),
            _img_tool_msg("3"),
            _img_tool_msg("4"),
        ]
        evicted = evict_stale_image_blocks(history, keep_latest=2)

        # Older frames 1 and 2 replaced with text markers; 3 and 4 preserved.
        for idx in (1, 2):
            nested = evicted[idx].content[0]["content"]  # type: ignore[index]
            assert nested[0]["text"].startswith("meta-")
            assert nested[1]["type"] == "text"
            assert "omitted" in nested[1]["text"]

        for idx in (3, 4):
            nested = evicted[idx].content[0]["content"]  # type: ignore[index]
            assert nested[1]["type"] == "image"

        # Original persisted history remains completely untouched.
        assert history[1].content[0]["content"][1]["type"] == "image"  # type: ignore[index]

    def test_negative_keep_latest_raises(self) -> None:
        with pytest.raises(ValueError, match="keep_latest"):
            evict_stale_image_blocks([], keep_latest=-1)
