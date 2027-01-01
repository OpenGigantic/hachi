"""The gateway's answer when the model's server sends no usable reply."""

from __future__ import annotations

from collections.abc import Iterator

import httpx
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from hachi.core.llm import ProviderReplyError
from hachi.gateway.errors import failed_turn_message, register_provider_error_handlers


def test_unusable_reply_answers_503_with_the_reason() -> None:
    """BB-1406, BB-1408: the web UI shows the message of a ``provider_unavailable`` error."""
    app = FastAPI()
    register_provider_error_handlers(app)

    @app.post("/turn")
    def turn() -> None:
        raise ProviderReplyError("http://127.0.0.1:1 sent a web page instead of a model's reply.")

    response = TestClient(app).post("/turn")

    assert response.status_code == 503
    assert response.json()["code"] == "provider_unavailable"
    assert "sent a web page" in response.json()["message"]


class _UnreadBody(httpx.SyncByteStream):
    def __iter__(self) -> Iterator[bytes]:
        yield b"never read"


def test_an_error_whose_body_nobody_read_still_has_a_reason() -> None:
    """BB-463: the event that ends the turn needs a reason, also for a streamed reply."""
    request = httpx.Request("POST", "http://127.0.0.1:1/v1/chat/completions")
    response = httpx.Response(400, stream=_UnreadBody(), request=request)
    error = httpx.HTTPStatusError("Bad Request", request=request, response=response)

    assert failed_turn_message(error) == "AI provider returned HTTP 400."


@pytest.mark.parametrize(
    ("status", "reason"),
    [
        (404, "The model `gpt-4o-mini` does not exist."),
        (400, "Function tools with reasoning_effort are not supported for this model."),
    ],
)
def test_a_model_that_cannot_answer_tells_how_to_choose_another(status: int, reason: str) -> None:
    """BB-478: providers remove models, and some refuse tools in the interface that Hachi uses."""
    request = httpx.Request("POST", "https://api.openai.com/v1/chat/completions")
    response = httpx.Response(status, json={"error": {"message": reason}}, request=request)
    error = httpx.HTTPStatusError("refused", request=request, response=response)

    message = failed_turn_message(error)

    assert reason in message
    assert "hachi models" in message
    assert "hachi config-set provider.model" in message


def test_list_wrapped_429_error_preserves_model_and_quota_details() -> None:
    """BB-1522: Google's OpenAI-compat endpoint wraps errors in a JSON list; extract the message."""
    quota_message = (
        "You exceeded your current quota, please check your plan and billing details. "
        "For more information on this error, head to: "
        "https://aistudio.google.com/docs/rate-limits. "
        "To monitor your current usage, head to: https://aistudio.google.com/rate-limit.\n"
        "* Quota exceeded for metric: generate_content_free_tier_requests, "
        "limit: 0, model: gemini-4-neon."
    )
    request = httpx.Request(
        "POST", "https://generativelanguage.googleapis.com/v1beta/openai/chat/completions"
    )
    response = httpx.Response(
        429,
        json=[{"error": {"code": 429, "message": quota_message, "status": "RESOURCE_EXHAUSTED"}}],
        request=request,
    )
    error = httpx.HTTPStatusError("Too Many Requests", request=request, response=response)

    message = failed_turn_message(error)

    assert "limit: 0, model: gemini-4-neon" in message
    assert '"error"' not in message
