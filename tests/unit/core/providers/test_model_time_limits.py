"""How long a model may take for a whole answer, when the settings limit the wait for its start."""

from __future__ import annotations

import pytest

from hachi.core.llm import AnthropicClient, OpenAICompatibleClient
from hachi.core.providers.anthropic_provider import AnthropicProvider
from hachi.core.providers.openai_compat_provider import OpenAICompatProvider


def test_a_short_wait_for_the_start_does_not_cut_off_a_claude_answer(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test-key")

    client = AnthropicProvider().build_llm_client("claude-haiku-4-5", timeout=5.0)

    assert isinstance(client, AnthropicClient)
    assert client._http.timeout.read == 600.0


def test_a_compatible_server_gets_the_time_of_the_settings() -> None:
    settings = {"kind": "openai-compatible", "base_url": "http://127.0.0.1:9/v1"}

    client = OpenAICompatProvider(provider_config=settings).build_llm_client("local", timeout=300.0)

    assert isinstance(client, OpenAICompatibleClient)
    assert client._http.timeout.read == 300.0
