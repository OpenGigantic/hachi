"""WhatsApp channel adapter and inbound webhook receiver.

Inbound messages (webhook server) are handled by :class:`WhatsAppWebhookServer`,
which exposes an HTTP endpoint compatible with Meta's and Twilio's webhook delivery.
Replies go out through the WhatsApp sender in
:mod:`hachi.integrations.messaging.whatsapp`, where the agent's messaging tools
use it too.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import http.server
import json
import logging
import urllib.parse
from collections.abc import Callable, Iterator
from dataclasses import dataclass, replace
from typing import Any

from hachi.channels.base import (
    EDITED_NOTICE,
    ChannelAdapter,
    InboundMessage,
    OutboundMessage,
    unreadable_notice,
)
from hachi.integrations.messaging.chat_text import WHATSAPP, split_with_symbols
from hachi.integrations.messaging.whatsapp import WhatsAppError, WhatsAppSender

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# ChannelAdapter (send-only; inbound arrives via the generic webhook)
# ---------------------------------------------------------------------------


class WhatsAppAdapter(ChannelAdapter):
    """Outbound WhatsApp adapter for the ChannelRouter.

    Inbound messages from WhatsApp arrive through the generic
    ``POST /channels/{channel}/inbound`` webhook, so no polling is required.
    This adapter only handles outbound sends.
    """

    name = "whatsapp"

    def __init__(self, sender: WhatsAppSender | None = None) -> None:
        self._sender = sender or WhatsAppSender.from_env()

    def poll_once(self) -> list[InboundMessage]:
        """Inbound handled by generic webhook; always returns empty."""
        return []

    def send(self, message: OutboundMessage) -> None:
        """Send an answer to ``message.recipient_id``, as several messages if it is long."""
        if not self._sender.is_configured():
            raise WhatsAppError(
                "WhatsApp is not configured. Set META_WHATSAPP_TOKEN + "
                "META_WHATSAPP_PHONE_ID or Twilio credentials."
            )
        for part in split_with_symbols(message.text, self._sender.max_text(), WHATSAPP):
            self._sender.send(to=message.recipient_id, text=part)


# ---------------------------------------------------------------------------
# Inbound webhook parsing
# ---------------------------------------------------------------------------


# What a message can hold instead of text, and how to name it to its sender. A reaction, a
# deleted message, and a notice from WhatsApp itself need no answer.
_UNREADABLE = {
    "image": "the photo",
    "audio": "the voice message or audio file",
    "video": "the video",
    "sticker": "the sticker",
    "document": "the file",
    "location": "the location",
    "contacts": "the contact",
    "order": "the order",
    "interactive": "the reply",
    "button": "the reply",
    "unsupported": "the message",
}


def parse_meta_webhook(body: bytes) -> list[InboundMessage]:
    """Parse the text messages in a Meta WhatsApp Cloud API webhook POST body.

    Handles the nested ``entry → changes → value → messages`` structure.
    Other message types (image, sticker, …) are skipped; :func:`unreadable_meta_messages`
    returns those that need a word.

    Args:
        body: Raw UTF-8 JSON bytes from the POST request.

    Returns:
        List of :class:`~hachi.channels.base.InboundMessage` objects (may be empty).
    """
    return [
        replace(message, text=text)
        for raw, message in _meta_messages(body)
        if raw.get("type") == "text" and (text := raw.get("text", {}).get("body", ""))
    ]


def unreadable_meta_messages(body: bytes) -> list[InboundMessage]:
    """Return what senders sent that Hachi can't work on, each with a notice to answer."""
    messages: list[InboundMessage] = []
    for raw, message in _meta_messages(body):
        kind = str(raw.get("type", ""))
        details = raw.get(kind)
        details = details if isinstance(details, dict) else {}
        if kind == "edit" or (kind == "unsupported" and details.get("type") == "edit"):
            messages.append(replace(message, notice=EDITED_NOTICE))
        elif kind in _UNREADABLE:
            notice = unreadable_notice(_UNREADABLE[kind], has_caption="caption" in details)
            messages.append(replace(message, notice=notice))
    return messages


def _meta_messages(body: bytes) -> Iterator[tuple[dict[str, Any], InboundMessage]]:
    """Yield each message of a delivery as Meta sent it, and as an empty InboundMessage."""
    try:
        data: dict[str, Any] = json.loads(body)
    except json.JSONDecodeError:
        return
    if data.get("object") != "whatsapp_business_account":
        return
    for entry in data.get("entry", []):
        for change in entry.get("changes", []):
            value = change.get("value", {})
            # Build a wa_id → display name map from contacts list.
            contacts: dict[str, str] = {
                c.get("wa_id", ""): c.get("profile", {}).get("name", "")
                for c in value.get("contacts", [])
            }
            for raw in value.get("messages", []):
                if sender_id := raw.get("from", ""):
                    yield (
                        raw,
                        InboundMessage(
                            channel="whatsapp",
                            sender_id=sender_id,
                            sender_name=contacts.get(sender_id, sender_id),
                            text="",
                            message_id=str(raw.get("id", "")),
                        ),
                    )


def parse_twilio_webhook(body: bytes) -> list[InboundMessage]:
    """Parse a Twilio WhatsApp webhook POST body (form-encoded) into inbound messages.

    Twilio delivers: ``From=whatsapp%3A%2B14155…&Body=Hello&MessageSid=SM…&NumMedia=0``

    Args:
        body: Raw URL-encoded form bytes from the POST request.

    Returns:
        List with at most one :class:`~hachi.channels.base.InboundMessage`. One with
        attached media has a notice to answer instead of a text.
    """
    try:
        params = urllib.parse.parse_qs(body.decode("utf-8", errors="replace"))
    except ValueError:
        return []

    raw_from = params.get("From", [""])[0]
    text = params.get("Body", [""])[0].strip()
    has_media = params.get("NumMedia", ["0"])[0] != "0"

    # Twilio prefixes sender with "whatsapp:"; strip it for a clean sender_id.
    sender_id = raw_from.removeprefix("whatsapp:").strip()
    if not sender_id or not (text or has_media):
        return []

    return [
        InboundMessage(
            channel="whatsapp",
            sender_id=sender_id,
            sender_name=params.get("ProfileName", [sender_id])[0],
            text="" if has_media else text,
            message_id=params.get("MessageSid", [""])[0],
            notice=unreadable_notice("the attachment", has_caption=bool(text)) if has_media else "",
        )
    ]


# ---------------------------------------------------------------------------
# Webhook HTTP server (stdlib only, no external deps)
# ---------------------------------------------------------------------------

_MAX_WEBHOOK_BODY_BYTES = 1_048_576  # 1 MiB ceiling for inbound webhook payloads


def verify_meta_signature(raw_body: bytes, signature_header: str, app_secret: str) -> bool:
    """Verify Meta's ``X-Hub-Signature-256`` HMAC-SHA256 header against *raw_body*."""
    if not app_secret or not signature_header or not signature_header.startswith("sha256="):
        return False
    provided = signature_header.removeprefix("sha256=").lower()
    expected = hmac.new(app_secret.encode("utf-8"), raw_body, hashlib.sha256).hexdigest()
    return hmac.compare_digest(provided.encode("utf-8"), expected.encode("utf-8"))


def verify_twilio_signature(
    url: str, raw_body: bytes, signature_header: str, auth_token: str
) -> bool:
    """Verify Twilio's ``X-Twilio-Signature`` HMAC-SHA1 header for a form POST."""
    if not auth_token or not signature_header or not url:
        return False
    pairs = urllib.parse.parse_qsl(
        raw_body.decode("utf-8", errors="replace"),
        keep_blank_values=True,
    )
    sorted_pairs = sorted(pairs, key=lambda item: item[0])
    payload = url + "".join(f"{key}{val}" for key, val in sorted_pairs)
    digest = hmac.new(auth_token.encode("utf-8"), payload.encode("utf-8"), hashlib.sha1).digest()
    expected = base64.b64encode(digest).decode("ascii")
    return hmac.compare_digest(signature_header.encode("utf-8"), expected.encode("utf-8"))


# Dispatcher: receives each allowed InboundMessage; its return value is ignored. The platform
# waits for the HTTP answer while it runs, so it hands the message on and returns.
WebhookDispatcher = Callable[[InboundMessage], object]


class _WhatsAppRequestHandler(http.server.BaseHTTPRequestHandler):
    """HTTP request handler for WhatsApp webhook delivery."""

    server: WhatsAppWebhookServer  # set on creation by HTTPServer

    def log_message(self, fmt: str, *args: object) -> None:  # silence default stderr spam
        pass

    def do_GET(self) -> None:
        """Handle Meta webhook verification challenge."""
        parsed = urllib.parse.urlparse(self.path)
        params = urllib.parse.parse_qs(parsed.query)

        mode = params.get("hub.mode", [""])[0]
        token = params.get("hub.verify_token", [""])[0]
        challenge = params.get("hub.challenge", [""])[0]

        expected = self.server.verify_token
        # BB-342: fail closed when no verify_token is configured.
        if (
            expected
            and mode == "subscribe"
            and hmac.compare_digest(token.encode("utf-8"), expected.encode("utf-8"))
        ):
            self._respond(200, challenge.encode())
        else:
            self._respond(403, b"Forbidden")

    def _read_post_body(self) -> bytes | None:
        raw_length = self.headers.get("Content-Length", "0")
        try:
            length = int(raw_length)
        except ValueError:
            self._respond(400, b"Invalid Content-Length")
            return None
        if length < 0:
            self._respond(400, b"Invalid Content-Length")
            return None
        if length > self.server.max_body_bytes:
            self._respond(413, b"Payload Too Large")
            return None
        return self.rfile.read(length) if length > 0 else b""

    def _twilio_candidate_urls(self) -> list[str]:
        if self.server.webhook_url:
            return [self.server.webhook_url]
        host_header = self.headers.get("Host")
        if host_header:
            return [f"https://{host_header}{self.path}", f"http://{host_header}{self.path}"]
        return [f"http://127.0.0.1:{self.server.server_address[1]}{self.path}"]

    def _verify_post_signature(self, body: bytes, *, is_twilio: bool) -> bool:
        if self.server.allow_unsigned:
            return True
        if is_twilio:
            sig = self.headers.get("X-Twilio-Signature", "")
            return any(
                verify_twilio_signature(url, body, sig, self.server.twilio_auth_token)
                for url in self._twilio_candidate_urls()
            )
        sig = self.headers.get("X-Hub-Signature-256", "")
        return verify_meta_signature(body, sig, self.server.app_secret)

    def do_POST(self) -> None:
        """Handle inbound message from Meta or Twilio."""
        body = self._read_post_body()
        if body is None:
            return

        content_type = self.headers.get("Content-Type", "").lower()
        is_twilio = "application/x-www-form-urlencoded" in content_type
        if not self._verify_post_signature(body, is_twilio=is_twilio):
            self._respond(403, b"Forbidden")
            return

        messages = (
            parse_twilio_webhook(body)
            if is_twilio
            else [*parse_meta_webhook(body), *unreadable_meta_messages(body)]
        )
        allowed = self.server.allowed_senders
        dispatcher = self.server.dispatcher

        for msg in messages:
            if allowed:
                if msg.sender_id not in allowed:
                    continue
            elif not self.server.allow_all_when_no_allowlist:
                continue
            if dispatcher:
                try:
                    dispatcher(msg)
                except Exception:
                    # One message that fails must not fail the delivery of the rest.
                    logger.exception("WhatsApp dispatcher failed on an inbound message")

        if is_twilio:
            # Twilio sends any other text to the sender as a message (BB-542).
            self._respond(200, b"<Response/>", "text/xml")
        else:
            self._respond(200, b"OK")

    def _respond(
        self, status: int, body: bytes, content_type: str = "text/plain; charset=utf-8"
    ) -> None:
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


@dataclass(frozen=True, slots=True)
class WhatsAppWebhookSecurity:
    """Webhook authentication, allowlist, and body-size settings."""

    verify_token: str = ""
    app_secret: str = ""
    twilio_auth_token: str = ""
    webhook_url: str = ""
    allow_unsigned: bool = False
    allow_all_when_no_allowlist: bool = False
    max_body_bytes: int = _MAX_WEBHOOK_BODY_BYTES


class WhatsAppWebhookServer(http.server.HTTPServer):
    """Stdlib HTTP server that receives WhatsApp webhook deliveries.

    Verifies webhook signatures (``X-Hub-Signature-256`` for Meta JSON payloads
    and ``X-Twilio-Signature`` for Twilio form payloads) and denies unknown
    senders by default unless ``allow_unsigned=True`` or
    ``allow_all_when_no_allowlist=True`` is explicitly enabled.
    """

    def __init__(
        self,
        *,
        host: str = "0.0.0.0",  # noqa: S104 - Meta and Twilio must reach the webhook
        port: int = 8080,
        verify_token: str = "",
        dispatcher: WebhookDispatcher | None = None,
        allowed_senders: set[str] | None = None,
    ) -> None:
        self.verify_token: str = verify_token
        self.app_secret: str = ""
        self.twilio_auth_token: str = ""
        self.webhook_url: str = ""
        self.allow_unsigned: bool = False
        self.allow_all_when_no_allowlist: bool = False
        self.max_body_bytes: int = _MAX_WEBHOOK_BODY_BYTES
        self.dispatcher = dispatcher
        self.allowed_senders = set(allowed_senders) if allowed_senders is not None else set()
        super().__init__((host, port), _WhatsAppRequestHandler)

    @classmethod
    def with_security(
        cls,
        *,
        host: str = "0.0.0.0",  # noqa: S104 - Meta and Twilio must reach the webhook
        port: int = 8080,
        security: WhatsAppWebhookSecurity,
        dispatcher: WebhookDispatcher | None = None,
        allowed_senders: set[str] | None = None,
    ) -> WhatsAppWebhookServer:
        """Construct a server configured with explicit *security* settings."""
        server = cls(
            host=host,
            port=port,
            verify_token=security.verify_token,
            dispatcher=dispatcher,
            allowed_senders=allowed_senders,
        )
        server.app_secret = security.app_secret
        server.twilio_auth_token = security.twilio_auth_token
        server.webhook_url = security.webhook_url.strip()
        server.allow_unsigned = security.allow_unsigned
        server.allow_all_when_no_allowlist = security.allow_all_when_no_allowlist
        server.max_body_bytes = security.max_body_bytes
        return server
