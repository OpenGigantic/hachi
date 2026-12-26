"""What the WhatsApp webhook answers to the service that delivers a message."""

from __future__ import annotations

import base64
import hashlib
import hmac
import threading
from collections.abc import Iterator
from urllib.parse import urlencode

import httpx
import pytest

from hachi.channels.whatsapp import WhatsAppWebhookSecurity, WhatsAppWebhookServer

TOKEN = "twilio-token"


@pytest.fixture
def url() -> Iterator[str]:
    """The address of a webhook server that takes messages from anyone."""
    server = WhatsAppWebhookServer.with_security(
        host="127.0.0.1",
        port=0,
        security=WhatsAppWebhookSecurity(verify_token="v", twilio_auth_token=TOKEN),
        dispatcher=lambda _message: None,
        allowed_senders={"whatsapp:+14155551234"},
    )
    thread = threading.Thread(target=server.serve_forever)
    thread.start()
    yield f"http://127.0.0.1:{server.server_address[1]}/"
    server.shutdown()
    thread.join()
    server.server_close()


def test_twilio_gets_an_answer_that_it_accepts(url: str) -> None:
    """BB-542: Twilio logged error 12300 for every message."""
    fields = {"From": "whatsapp:+14155551234", "Body": "hi", "MessageSid": "SM1"}
    signed = url + "".join(f"{name}{fields[name]}" for name in sorted(fields))
    digest = hmac.new(TOKEN.encode(), signed.encode(), hashlib.sha1).digest()

    answer = httpx.post(
        url,
        content=urlencode(fields),
        headers={
            "Content-Type": "application/x-www-form-urlencoded",
            "X-Twilio-Signature": base64.b64encode(digest).decode(),
        },
    )

    assert answer.status_code == 200
    assert answer.headers["Content-Type"] == "text/xml"
    assert answer.text == "<Response/>"  # Any other text would reach the sender as a message.


def test_the_challenge_of_meta_comes_back_as_plain_text(url: str) -> None:
    query = {"hub.mode": "subscribe", "hub.verify_token": "v", "hub.challenge": "<b>1</b>"}

    answer = httpx.get(url, params=query)

    assert answer.text == "<b>1</b>"
    assert answer.headers["Content-Type"].startswith("text/plain")
