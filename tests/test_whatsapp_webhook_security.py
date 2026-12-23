"""Regression tests for WhatsApp webhook signature verification and fail-closed defaults."""

from __future__ import annotations

import base64
import hashlib
import hmac
import http.client
import json
import threading
import urllib.parse
from collections.abc import Iterator
from contextlib import contextmanager

from hachi.channels.base import InboundMessage
from hachi.channels.whatsapp import WhatsAppWebhookSecurity, WhatsAppWebhookServer


def _meta_body(sender: str = "+14155551234", text: str = "hi") -> bytes:
    return json.dumps(
        {
            "object": "whatsapp_business_account",
            "entry": [
                {
                    "changes": [
                        {
                            "value": {
                                "contacts": [],
                                "messages": [
                                    {
                                        "from": sender,
                                        "id": "wamid.1",
                                        "type": "text",
                                        "text": {"body": text},
                                    }
                                ],
                            }
                        }
                    ]
                }
            ],
        }
    ).encode()


def _twilio_body(sender: str = "whatsapp:+14155551234", text: str = "hi") -> bytes:
    return urllib.parse.urlencode({"From": sender, "Body": text, "AccountSid": "AC123"}).encode()


def _meta_sig(body: bytes, secret: str) -> str:
    return "sha256=" + hmac.new(secret.encode("utf-8"), body, hashlib.sha256).hexdigest()


def _twilio_sig(url: str, body: bytes, token: str) -> str:
    pairs = urllib.parse.parse_qsl(body.decode("utf-8"), keep_blank_values=True)
    payload = url + "".join(f"{k}{v}" for k, v in sorted(pairs, key=lambda item: item[0]))
    digest = hmac.new(token.encode("utf-8"), payload.encode("utf-8"), hashlib.sha1).digest()
    return base64.b64encode(digest).decode("ascii")


@contextmanager
def _running_server(
    *,
    dispatcher: object | None = None,
    allowed_senders: set[str] | None = None,
    **security_kwargs: object,
) -> Iterator[WhatsAppWebhookServer]:
    security = WhatsAppWebhookSecurity(**security_kwargs)  # type: ignore[arg-type]
    srv = WhatsAppWebhookServer.with_security(
        host="127.0.0.1",
        port=0,
        security=security,
        dispatcher=dispatcher,  # type: ignore[arg-type]
        allowed_senders=allowed_senders,
    )
    thread = threading.Thread(target=srv.serve_forever, daemon=True)
    thread.start()
    try:
        yield srv
    finally:
        srv.shutdown()
        srv.server_close()


def _post(
    srv: WhatsAppWebhookServer,
    body: bytes,
    headers: dict[str, str] | None = None,
) -> tuple[int, bytes]:
    conn = http.client.HTTPConnection("127.0.0.1", srv.server_address[1], timeout=5)
    conn.request("POST", "/", body=body, headers=headers or {"Content-Type": "application/json"})
    resp = conn.getresponse()
    data = resp.read()
    conn.close()
    return resp.status, data


def test_unsigned_meta_post_rejected_with_and_without_secret() -> None:
    """Unsigned Meta POSTs must fail closed whether or not app_secret is set."""
    dispatched: list[InboundMessage] = []
    body = _meta_body()

    with _running_server(
        verify_token="vt",
        allowed_senders={"+14155551234"},
        dispatcher=dispatched.append,
    ) as srv:
        status, _ = _post(srv, body)
        assert status == 403
        assert dispatched == []

    with _running_server(
        app_secret="meta-secret",
        allowed_senders={"+14155551234"},
        dispatcher=dispatched.append,
    ) as srv:
        status_missing, _ = _post(srv, body)
        status_bad, _ = _post(
            srv,
            body,
            {"Content-Type": "application/json", "X-Hub-Signature-256": "sha256=deadbeef"},
        )
        assert status_missing == 403
        assert status_bad == 403
        assert dispatched == []


def test_valid_meta_signature_accepted_for_allowed_sender() -> None:
    """Signed Meta POSTs with a valid X-Hub-Signature-256 must be dispatched."""
    dispatched: list[InboundMessage] = []
    body = _meta_body(text="authorized prompt")
    secret = "meta-secret"

    with _running_server(
        app_secret=secret,
        allowed_senders={"+14155551234"},
        dispatcher=dispatched.append,
    ) as srv:
        status, _ = _post(
            srv,
            body,
            {"Content-Type": "application/json", "X-Hub-Signature-256": _meta_sig(body, secret)},
        )
        assert status == 200
        assert [m.text for m in dispatched] == ["authorized prompt"]


def test_twilio_signature_enforced_when_form_encoded() -> None:
    """Twilio POSTs must verify X-Twilio-Signature against TWILIO auth token."""
    dispatched: list[InboundMessage] = []
    body = _twilio_body(text="via twilio")
    token = "twilio-token"
    webhook_url = "https://example.test/whatsapp"

    with _running_server(
        twilio_auth_token=token,
        webhook_url=webhook_url,
        allowed_senders={"+14155551234"},
        dispatcher=dispatched.append,
    ) as srv:
        bad_status, _ = _post(
            srv,
            body,
            {
                "Content-Type": "application/x-www-form-urlencoded",
                "X-Twilio-Signature": "invalid",
            },
        )
        assert bad_status == 403
        assert dispatched == []

        ok_status, _ = _post(
            srv,
            body,
            {
                "Content-Type": "application/x-www-form-urlencoded",
                "X-Twilio-Signature": _twilio_sig(webhook_url, body, token),
            },
        )
        assert ok_status == 200
        assert [m.text for m in dispatched] == ["via twilio"]


def test_get_challenge_rejects_empty_verify_token() -> None:
    """Meta GET verification must fail closed when verify_token is empty."""
    with _running_server(verify_token="") as srv:
        conn = http.client.HTTPConnection("127.0.0.1", srv.server_address[1], timeout=5)
        conn.request(
            "GET",
            "/?hub.mode=subscribe&hub.verify_token=anything&hub.challenge=abc123",
        )
        resp = conn.getresponse()
        conn.close()
        assert resp.status == 403


def test_empty_allowlist_denies_by_default_until_opted_in() -> None:
    """Without allow_all_when_no_allowlist=True, an empty allowlist admits nobody."""
    dispatched: list[InboundMessage] = []
    body = _meta_body(sender="+19999999999", text="open?")
    secret = "meta-secret"
    headers = {"Content-Type": "application/json", "X-Hub-Signature-256": _meta_sig(body, secret)}

    with _running_server(app_secret=secret, dispatcher=dispatched.append) as srv:
        status, _ = _post(srv, body, headers)
        assert status == 200
        assert dispatched == []

    with _running_server(
        app_secret=secret,
        allow_all_when_no_allowlist=True,
        dispatcher=dispatched.append,
    ) as srv:
        status, _ = _post(srv, body, headers)
        assert status == 200
        assert len(dispatched) == 1


def test_invalid_or_oversized_content_length_rejected_cleanly() -> None:
    """Malformed or oversized Content-Length must return 400 or 413 instead of crashing/OOM."""
    body = _meta_body()
    with _running_server(allow_unsigned=True, max_body_bytes=32) as srv:
        bad_status, _ = _post(
            srv,
            b"x",
            {"Content-Type": "application/json", "Content-Length": "not-an-int"},
        )
        assert bad_status == 400

        conn = http.client.HTTPConnection("127.0.0.1", srv.server_address[1], timeout=5)
        conn.request(
            "POST",
            "/",
            body=body,
            headers={"Content-Type": "application/json", "Content-Length": str(len(body))},
        )
        big_status = conn.getresponse().status
        conn.close()
        assert big_status == 413


def test_non_ascii_meta_signature_returns_403_instead_of_type_error() -> None:
    """Non-ASCII X-Hub-Signature-256 must return 403 cleanly rather than crashing."""
    body = _meta_body()
    with _running_server(app_secret="meta-secret", allowed_senders={"+14155551234"}) as srv:
        conn = http.client.HTTPConnection("127.0.0.1", srv.server_address[1], timeout=5)
        conn.request(
            "POST",
            "/",
            body=body,
            headers={
                "Content-Type": "application/json",
                "X-Hub-Signature-256": "sha256=\u00e9",
            },
        )
        # Note: http.client encodes header values as latin-1, matching raw wire bytes.
        resp = conn.getresponse()
        resp.read()
        conn.close()
        assert resp.status == 403


def test_non_ascii_twilio_signature_returns_403_instead_of_type_error() -> None:
    """Non-ASCII X-Twilio-Signature must return 403 cleanly rather than crashing."""
    body = _twilio_body()
    with _running_server(
        twilio_auth_token="twilio-token",
        webhook_url="https://example.test/whatsapp",
        allowed_senders={"+14155551234"},
    ) as srv:
        status, _ = _post(
            srv,
            body,
            {
                "Content-Type": "application/x-www-form-urlencoded",
                "X-Twilio-Signature": "\u00e9",
            },
        )
        assert status == 403


def test_non_ascii_verify_token_returns_403_instead_of_type_error() -> None:
    """URL-encoded non-ASCII hub.verify_token must return 403 cleanly rather than crashing."""
    with _running_server(verify_token="secret-token") as srv:
        conn = http.client.HTTPConnection("127.0.0.1", srv.server_address[1], timeout=5)
        conn.request(
            "GET",
            "/?hub.mode=subscribe&hub.verify_token=%C3%A9&hub.challenge=abc123",
        )
        resp = conn.getresponse()
        resp.read()
        conn.close()
        assert resp.status == 403
