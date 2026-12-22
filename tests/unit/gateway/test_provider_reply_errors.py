"""The gateway's answer when the model's server sends no usable reply."""

from __future__ import annotations

from fastapi import FastAPI
from fastapi.testclient import TestClient

from hachi.core.llm import ProviderReplyError
from hachi.gateway.errors import register_provider_error_handlers


def test_unusable_reply_answers_503_with_the_reason() -> None:
    """BB-354, BB-356: the web UI shows the message of a ``provider_unavailable`` error."""
    app = FastAPI()
    register_provider_error_handlers(app)

    @app.post("/turn")
    def turn() -> None:
        raise ProviderReplyError("http://127.0.0.1:1 sent a web page instead of a model's reply.")

    response = TestClient(app).post("/turn")

    assert response.status_code == 503
    assert response.json()["code"] == "provider_unavailable"
    assert "sent a web page" in response.json()["message"]
