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
import threading
import urllib.parse
from collections import OrderedDict
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from typing import Any

from hachi.channels.base import ChannelAdapter, InboundMessage, OutboundMessage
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
        """Send a WhatsApp message to ``message.recipient_id``."""
        if not self._sender.is_configured():
            raise WhatsAppError(
                "WhatsApp is not configured. Set META_WHATSAPP_TOKEN + "
                "META_WHATSAPP_PHONE_ID or Twilio credentials."
            )
        self._sender.send(to=message.recipient_id, text=message.text)


# ---------------------------------------------------------------------------
# Inbound webhook parsing
# ---------------------------------------------------------------------------


def parse_meta_webhook(body: bytes) -> list[InboundMessage]:
    """Parse a Meta WhatsApp Cloud API webhook POST body into inbound messages.

    Handles the nested ``entry → changes → value → messages`` structure.
    Non-text message types (image, sticker, …) are skipped.

    Args:
        body: Raw UTF-8 JSON bytes from the POST request.

    Returns:
        List of :class:`~hachi.channels.base.InboundMessage` objects (may be empty).
    """
    try:
        data: dict[str, Any] = json.loads(body)
    except json.JSONDecodeError:
        return []

    if data.get("object") != "whatsapp_business_account":
        return []

    results: list[InboundMessage] = []
    for entry in data.get("entry", []):
        for change in entry.get("changes", []):
            value = change.get("value", {})
            # Build a wa_id → display name map from contacts list.
            contacts: dict[str, str] = {
                c.get("wa_id", ""): c.get("profile", {}).get("name", "")
                for c in value.get("contacts", [])
            }
            for msg in value.get("messages", []):
                if msg.get("type") != "text":
                    continue
                sender_id = msg.get("from", "")
                text = msg.get("text", {}).get("body", "")
                if not sender_id or not text:
                    continue
                sender_name = contacts.get(sender_id, sender_id)
                results.append(
                    InboundMessage(
                        channel="whatsapp",
                        sender_id=sender_id,
                        sender_name=sender_name,
                        text=text,
                        message_id=str(msg.get("id", "")),
                    )
                )
    return results


def parse_twilio_webhook(body: bytes) -> list[InboundMessage]:
    """Parse a Twilio WhatsApp webhook POST body (form-encoded) into inbound messages.

    Twilio delivers: ``From=whatsapp%3A%2B14155…&Body=Hello&AccountSid=…``

    Args:
        body: Raw URL-encoded form bytes from the POST request.

    Returns:
        List with at most one :class:`~hachi.channels.base.InboundMessage`.
    """
    try:
        params = urllib.parse.parse_qs(body.decode("utf-8", errors="replace"))
    except ValueError:
        return []

    raw_from = params.get("From", [""])[0]
    text = params.get("Body", [""])[0].strip()

    # Twilio prefixes sender with "whatsapp:"; strip it for a clean sender_id.
    sender_id = raw_from.removeprefix("whatsapp:").strip()
    if not sender_id or not text:
        return []

    return [
        InboundMessage(
            channel="whatsapp",
            sender_id=sender_id,
            sender_name=params.get("ProfileName", [sender_id])[0],
            text=text,
            message_id=params.get("MessageSid", [""])[0].strip(),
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


# Dispatcher: receives each allowed InboundMessage; its return value is ignored.
WebhookDispatcher = Callable[[InboundMessage], object]

_DEDUP_MAX_IDS = 4096
_ASYNC_DISPATCH_WORKERS = 4


class _MessageDeduplicator:
    """Thread-safe bounded LRU set for platform webhook message IDs (BB-372)."""

    def __init__(self, max_entries: int = _DEDUP_MAX_IDS) -> None:
        self._max_entries = max_entries
        self._lock = threading.Lock()
        self._seen: OrderedDict[str, None] = OrderedDict()

    def is_duplicate(self, message_id: str) -> bool:
        """Record *message_id* and return True if it was already seen."""
        if not message_id:
            return False
        with self._lock:
            if message_id in self._seen:
                self._seen.move_to_end(message_id)
                return True
            self._seen[message_id] = None
            while len(self._seen) > self._max_entries:
                self._seen.popitem(last=False)
            return False


def _run_dispatcher(dispatcher: WebhookDispatcher, msg: InboundMessage) -> None:
    """Invoke *dispatcher* while isolating exceptions per message."""
    try:
        dispatcher(msg)
    except Exception:
        # One message that fails must not fail the delivery of the rest.
        logger.exception("WhatsApp dispatcher failed on an inbound message")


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

        messages = parse_twilio_webhook(body) if is_twilio else parse_meta_webhook(body)
        allowed = self.server.allowed_senders
        dispatcher = self.server.dispatcher

        for msg in messages:
            if allowed:
                if msg.sender_id not in allowed:
                    continue
            elif not self.server.allow_all_when_no_allowlist:
                continue
            if self.server.is_duplicate_message(msg.message_id):
                continue
            if dispatcher:
                self.server.dispatch_message(dispatcher, msg)

        self._respond(200, b"OK")

    def _respond(self, status: int, body: bytes) -> None:
        self.send_response(status)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


@dataclass(frozen=True, slots=True)
class WhatsAppWebhookSecurity:
    """Webhook authentication, allowlist, async-ack, and body-size settings."""

    verify_token: str = ""
    app_secret: str = ""
    twilio_auth_token: str = ""
    webhook_url: str = ""
    allow_unsigned: bool = False
    allow_all_when_no_allowlist: bool = False
    max_body_bytes: int = _MAX_WEBHOOK_BODY_BYTES
    async_dispatch: bool = False


class WhatsAppWebhookServer(http.server.ThreadingHTTPServer):
    """Stdlib threaded HTTP server that receives WhatsApp webhook deliveries.

    Verifies webhook signatures (``X-Hub-Signature-256`` for Meta JSON payloads
    and ``X-Twilio-Signature`` for Twilio form payloads), deduplicates replayed
    platform message IDs, optionally acknowledges requests before dispatching on
    a bounded worker pool (``async_dispatch=True``), and denies unknown senders
    by default unless explicitly opted in.
    """

    daemon_threads = True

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
        self.async_dispatch: bool = False
        self.dispatcher = dispatcher
        self.allowed_senders = set(allowed_senders) if allowed_senders is not None else set()
        self._dedup = _MessageDeduplicator()
        self._pool_lock = threading.Lock()
        self._dispatch_pool: ThreadPoolExecutor | None = None
        super().__init__((host, port), _WhatsAppRequestHandler)

    def is_duplicate_message(self, message_id: str) -> bool:
        """Return True if *message_id* was already processed by this server."""
        return self._dedup.is_duplicate(message_id)

    def dispatch_message(self, dispatcher: WebhookDispatcher, msg: InboundMessage) -> None:
        """Dispatch *msg* inline or on the bounded worker pool when async_dispatch is set."""
        if not self.async_dispatch:
            _run_dispatcher(dispatcher, msg)
            return
        with self._pool_lock:
            if self._dispatch_pool is None:
                self._dispatch_pool = ThreadPoolExecutor(
                    max_workers=_ASYNC_DISPATCH_WORKERS,
                    thread_name_prefix="hachi-whatsapp",
                )
            pool = self._dispatch_pool
        pool.submit(_run_dispatcher, dispatcher, msg)

    def server_close(self) -> None:
        """Close the listening socket and shut down any background dispatch pool."""
        with self._pool_lock:
            pool = self._dispatch_pool
            self._dispatch_pool = None
        if pool is not None:
            pool.shutdown(wait=False, cancel_futures=False)
        super().server_close()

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
        server.async_dispatch = security.async_dispatch
        return server
