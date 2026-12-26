"""Hachi's default models exist, and requests follow the rules of the providers' current models.

The facts were read on 2026-12-23 from these pages:

- https://platform.claude.com/docs/en/about-claude/model-deprecations
- https://developers.openai.com/api/docs/deprecations
- https://developers.openai.com/api/docs/guides/reasoning
- https://console.groq.com/docs/deprecations
- https://docs.together.ai/docs/deprecations
- https://api-docs.deepseek.com/updates
- https://api-docs.deepseek.com/guides/thinking_mode
- https://ai.google.dev/gemini-api/docs/deprecations
"""

from __future__ import annotations

import json
from typing import Any

import httpx
import pytest

from hachi.core.config import DEFAULT_MODEL, ResolvedConfig, RoutingSettings, default_model_for
from hachi.core.llm import Message, create_llm_client, known_pricing, known_voice_cost

# Shut down already, or on the given day.
GONE = {
    "gpt-4.1",  # 2027-01-14
    "gpt-4.1-mini",  # 2027-01-14
    "gpt-4o",  # 2027-01-14
    "gpt-4o-mini",  # 2027-01-14
    "openai/gpt-4o-mini",
    "claude-opus-4-5",  # 2027-01-22
    "deepseek-chat",
    "deepseek-reasoner",
    "gemini-2.0-flash",
    "gemini-2.5-pro",
    "llama-3.1-8b-instant",
    "llama-3.3-70b-versatile",
    "meta-llama/Llama-3.3-70B-Instruct-Turbo",
}
HOSTED = ("anthropic", "openai-compatible", "openrouter", "groq", "together", "deepseek", "gemini")
TOOLS = [{"name": "read_file", "description": "Read a file.", "input_schema": {"type": "object"}}]


@pytest.mark.parametrize("kind", HOSTED)
def test_the_default_model_of_a_provider_exists_and_has_a_price(kind: str) -> None:
    """BB-478: a new user of four providers got an error for the first message."""
    model = default_model_for(kind)

    assert model
    assert model not in GONE
    assert known_pricing(model) is not None  # Without a price, no cap on dollars can work.


def test_every_place_uses_the_same_default_model() -> None:
    settings = ResolvedConfig()

    assert settings.provider.model == DEFAULT_MODEL
    assert RoutingSettings().default_model is None  # The provider's model is used.
    assert default_model_for("anthropic") == DEFAULT_MODEL


def _send(monkeypatch: pytest.MonkeyPatch, *, streams: bool = False, **settings: Any) -> Any:
    """Send one request with a tool, and return its body."""
    bodies: list[dict[str, Any]] = []

    def answer(_client: httpx.Client, request: httpx.Request, **_kwargs: Any) -> httpx.Response:
        bodies.append(json.loads(request.content))
        choice = {"message": {"content": "Hi."}, "delta": {"content": "Hi."}}
        body = json.dumps({"choices": [{**choice, "finish_reason": "stop"}]})
        text = f"data: {body}\n\ndata: [DONE]\n\n" if streams else body
        return httpx.Response(200, text=text, request=request)

    monkeypatch.setattr(httpx.Client, "send", answer)
    client = create_llm_client({"api_key_env": "CHOSEN_KEY", **settings})
    question = [Message(role="user", content="Hello")]
    if streams:
        list(client.generate_stream(question, tools=TOOLS))
    else:
        client.generate(question, tools=TOOLS)
    return bodies[0]


@pytest.fixture(autouse=True)
def _key(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("CHOSEN_KEY", "made-up")
    monkeypatch.delenv("OPENAI_BASE_URL", raising=False)


@pytest.mark.parametrize("streams", [False, True])
@pytest.mark.parametrize("model", ["gpt-6-luna", "gpt-5.4-mini", "gpt-5.6-luna"])
def test_openai_gets_tools_without_reasoning(
    monkeypatch: pytest.MonkeyPatch, model: str, streams: bool
) -> None:
    """BB-478: from GPT-5.4 on, chat completions refuse tools together with reasoning."""
    body = _send(monkeypatch, kind="openai-compatible", model=model, streams=streams)

    assert body["reasoning_effort"] == "none"
    assert body["max_completion_tokens"] == 4096
    assert "max_tokens" not in body  # Reasoning models reject the old name.


@pytest.mark.parametrize("model", ["gpt-4o", "gpt-5", "gpt-5-mini", "gpt-5.3", "o3"])
def test_older_openai_models_keep_their_own_reasoning(
    monkeypatch: pytest.MonkeyPatch, model: str
) -> None:
    body = _send(monkeypatch, kind="openai-compatible", model=model)

    assert "reasoning_effort" not in body  # They reject "none".
    assert body["max_completion_tokens"] == 4096


def test_deepseek_answers_without_thinking(monkeypatch: pytest.MonkeyPatch) -> None:
    """BB-478: with thinking on, DeepSeek refuses a request that doesn't repeat its thoughts."""
    body = _send(monkeypatch, kind="deepseek", model="deepseek-flash")

    assert body["thinking"] == {"type": "disabled"}


@pytest.mark.parametrize(
    "settings",
    [
        {"kind": "openai-compatible", "model": "gpt-6-luna", "base_url": "http://127.0.0.1:9/v1"},
        {"kind": "groq", "model": "openai/gpt-oss-120b"},
        {"kind": "together", "model": "meta-models/Muse-Glimmer-30B"},
        {"kind": "openrouter", "model": "openai/gpt-6-luna"},
        {"kind": "gemini", "model": "gemini-3.5-flash-lite"},
    ],
)
def test_other_servers_get_only_the_shared_fields(
    monkeypatch: pytest.MonkeyPatch, settings: dict[str, str]
) -> None:
    body = _send(monkeypatch, **settings)

    assert set(body) == {"model", "messages", "max_tokens", "tools", "tool_choice"}


@pytest.mark.parametrize("model", [None, DEFAULT_MODEL, "claude-haiku-4-5"])
def test_gemini_without_a_model_of_its_own_uses_its_default(
    monkeypatch: pytest.MonkeyPatch, model: str | None
) -> None:
    chosen = {"model": model} if model else {}

    assert _send(monkeypatch, kind="gemini", **chosen)["model"] == default_model_for("gemini")


def test_the_replacement_for_whisper_has_a_price() -> None:
    """A spending cap needs the price of the model that the voice guide recommends."""
    assert known_voice_cost("stt", "gpt-transcribe", 10) == pytest.approx(0.045)
