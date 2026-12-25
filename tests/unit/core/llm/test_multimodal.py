"""Unit tests for OpenAI multimodal message adaptation and reasoning options."""

from __future__ import annotations

import pytest

from hachi.core.llm import Message, OpenAICompatibleClient
from hachi.core.llm._multimodal import (
    adapt_user_blocks,
    apply_reasoning_options,
    estimate_block_chars,
)


class TestMultimodalAdaptation:
    """Verify Anthropic-style image blocks inside tool_result survive OpenAI adaptation."""

    def test_tool_result_base64_image_produces_trailing_user_image_url(self) -> None:
        blocks = [
            {
                "type": "tool_result",
                "tool_use_id": "call_1",
                "content": [
                    {"type": "text", "text": '{"ok":true}'},
                    {
                        "type": "image",
                        "source": {
                            "type": "base64",
                            "media_type": "image/jpeg",
                            "data": "QUJD",
                        },
                    },
                ],
            }
        ]
        adapted = adapt_user_blocks(blocks)
        assert len(adapted) == 2
        assert adapted[0] == {
            "role": "tool",
            "tool_call_id": "call_1",
            "content": '{"ok":true}',
        }
        assert adapted[1]["role"] == "user"
        assert adapted[1]["content"][1] == {
            "type": "image_url",
            "image_url": {"url": "data:image/jpeg;base64,QUJD"},
        }

    def test_plain_tool_result_emits_no_extra_user_message(self) -> None:
        adapted = adapt_user_blocks(
            [{"type": "tool_result", "tool_use_id": "call_2", "content": "plain"}]
        )
        assert adapted == [{"role": "tool", "tool_call_id": "call_2", "content": "plain"}]

    def test_reasoning_options_and_client_payload(self) -> None:
        client = OpenAICompatibleClient(
            base_url="http://localhost:8000/v1",
            model="test-model",
        )
        client.configure_reasoning(effort="low")
        try:
            _, payload = client._build_request(
                [Message(role="user", content="hello")],
                system_prompt="sys",
                tools=None,
                dynamic_system=None,
            )
            assert payload["reasoning_effort"] == "low"
            assert "chat_template_kwargs" not in payload
        finally:
            client.close()

    def test_thinking_false_sets_chat_template_kwargs(self) -> None:
        payload: dict[str, object] = {}
        apply_reasoning_options(payload, thinking=False)
        assert payload["chat_template_kwargs"] == {"thinking": False}

    def test_invalid_reasoning_effort_raises(self) -> None:
        with pytest.raises(ValueError, match="Unsupported reasoning_effort"):
            apply_reasoning_options({}, reasoning_effort="turbo")

    def test_estimate_block_chars_caps_base64_images(self) -> None:
        huge_img = {
            "type": "tool_result",
            "tool_use_id": "call_1",
            "content": [
                {"type": "text", "text": "ok"},
                {
                    "type": "image",
                    "source": {"type": "base64", "media_type": "image/jpeg", "data": "A" * 200_000},
                },
            ],
        }
        assert estimate_block_chars(huge_img) < 5_000
