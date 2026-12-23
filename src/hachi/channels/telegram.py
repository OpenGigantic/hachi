"""Telegram reference adapter.

Implements the :class:`~hachi.channels.base.ChannelAdapter` contract over
Telegram's Bot API (long-polling ``getUpdates`` + ``sendMessage``). Running it
live needs a bot token from @BotFather, but the update-parsing logic is a pure
function so it is unit-tested without a network.

Optional command registry
-------------------------
Pass a :class:`~hachi.channels.telegram_commands.TelegramCommandRegistry`
as ``command_registry`` to enable auto-skill creation for Telegram ``/commands``.
When present, ``poll_once`` runs every parsed message batch through the registry
before returning it: new commands get a stub .og skill written to disk and are
annotated for the agent.
"""

from __future__ import annotations

import logging
from http import HTTPStatus
from typing import TYPE_CHECKING, Any

import httpx

from hachi.channels.base import (
    EDITED_NOTICE,
    ChannelAdapter,
    InboundMessage,
    OutboundMessage,
    unreadable_notice,
)
from hachi.core.errors import HachiError
from hachi.integrations.messaging.chat_text import parse_markdown, split_text, utf16_length

if TYPE_CHECKING:
    from collections.abc import Mapping

    from hachi.channels.telegram_commands import TelegramCommandRegistry
    from hachi.integrations.messaging.chat_text import Style, StyledText

logger = logging.getLogger(__name__)

_API = "https://api.telegram.org/bot{token}/{method}"
# Safe URL template for logging; the token placeholder is never filled with the real value.
_API_LOG = "https://api.telegram.org/bot<redacted>/{method}"


_MAX_TEXT = 4096
_ENTITY_TYPES: Mapping[Style, str] = {
    "bold": "bold",
    "italic": "italic",
    "strike": "strikethrough",
    "code": "code",
    "block": "pre",
    "link": "text_link",
}

# What a message can hold instead of text, and how to name it to its sender.
_UNREADABLE = {
    "photo": "the photo",
    "voice": "the voice message",
    "audio": "the audio file",
    "video": "the video",
    "video_note": "the video message",
    "animation": "the animation",
    "sticker": "the sticker",
    "document": "the file",
    "location": "the location",
    "contact": "the contact",
    "poll": "the poll",
    "checklist": "the checklist",
    "dice": "the animated emoji",
    "paid_media": "the paid photo or video",
    "story": "the story",
}


class TelegramError(HachiError):
    """Raised when the Telegram Bot API rejects a call."""


def raise_for_telegram_status(response: httpx.Response, method: str) -> None:
    """Raise :class:`TelegramError` for an error response.

    httpx puts the request URL in its error message, and the URL holds the bot
    token, so the error names only the method and the status.

    Args:
        response: The Bot API response.
        method: The Bot API method that was called, such as ``getUpdates``.

    Raises:
        TelegramError: The response status isn't 2xx.
    """
    try:
        response.raise_for_status()
    except httpx.HTTPStatusError as exc:
        rejected = exc.response
        raise TelegramError(
            f"Telegram API {method} failed: "
            f"HTTP Error {rejected.status_code}: {rejected.reason_phrase}",
            http_status=rejected.status_code,
        ) from None


def parse_updates(updates: list[dict[str, Any]]) -> list[InboundMessage]:
    """Convert the new text messages in ``getUpdates`` results into InboundMessages.

    Ignores every other update; :func:`unreadable_updates` returns those that need a word.
    Pure: no I/O.
    """
    return [
        _inbound(update, message, text=str(message["text"]))
        for update in updates
        if isinstance(message := update.get("message"), dict) and message.get("text")
    ]


def unreadable_updates(updates: list[dict[str, Any]]) -> list[InboundMessage]:
    """Return what senders sent that Hachi can't work on, each with a notice to answer.

    An edited message isn't run again, because Telegram also reports changes that the sender
    didn't make. The photos of one album share an id, so they get one answer.
    """
    messages: list[InboundMessage] = []
    for update in updates:
        message, edited = update.get("message"), update.get("edited_message")
        if isinstance(edited, dict) and (edited.get("text") or edited.get("caption")):
            messages.append(_inbound(update, edited, notice=EDITED_NOTICE))
        elif isinstance(message, dict):
            content = next((name for kind, name in _UNREADABLE.items() if kind in message), "")
            if content:
                notice = unreadable_notice(content, has_caption="caption" in message)
                messages.append(_inbound(update, message, notice=notice))
    return messages


def _inbound(
    update: dict[str, Any], message: dict[str, Any], *, text: str = "", notice: str = ""
) -> InboundMessage:
    chat = message.get("chat", {}) or {}
    sender = message.get("from", {}) or {}
    album = message.get("media_group_id")
    return InboundMessage(
        channel="telegram",
        sender_id=str(chat.get("id", "")),
        text=text,
        sender_name=str(sender.get("username") or sender.get("first_name") or ""),
        message_id=f"album:{album}" if album else str(update.get("update_id", "")),
        notice=notice,
    )


def latest_offset(updates: list[dict[str, Any]], current: int) -> int:
    """Return the next ``getUpdates`` offset given a batch (pure)."""
    if not updates:
        return current
    return max(int(u.get("update_id", current - 1)) for u in updates) + 1


class TelegramAdapter(ChannelAdapter):
    """Long-polling Telegram bot transport."""

    name = "telegram"

    def __init__(
        self,
        token: str,
        *,
        timeout: int = 30,
        command_registry: TelegramCommandRegistry | None = None,
    ) -> None:
        if not token:
            raise ValueError("Telegram bot token is required")
        self._token = token
        self._timeout = timeout
        self._offset = 0
        self._command_registry = command_registry

    def _call(self, method: str, params: dict[str, Any]) -> dict[str, Any]:
        # Build the real URL with the token only for the actual request.
        # Never log the full URL: the token embedded in the path would be captured
        # by proxies, log aggregators, and DEBUG-level log consumers.
        url = _API.format(token=self._token, method=method)
        logger.debug("Telegram API call: %s", _API_LOG.format(method=method))
        with httpx.Client(timeout=self._timeout + 5, follow_redirects=False) as client:
            response = client.post(url, json=params, headers={"Content-Type": "application/json"})
            raise_for_telegram_status(response, method)
            result = response.json()
        return result if isinstance(result, dict) else {}

    def poll_once(self) -> list[InboundMessage]:
        """Fetch the new messages, also those that Hachi can only answer with a notice."""
        result = self._call("getUpdates", {"offset": self._offset, "timeout": self._timeout})
        if not result.get("ok", True):
            logger.warning(
                "Telegram getUpdates returned ok=false: %s", result.get("description", result)
            )
            return []
        updates = result.get("result", []) or []
        self._offset = latest_offset(updates, self._offset)
        messages = [
            message
            for update in updates
            for message in (*parse_updates([update]), *unreadable_updates([update]))
        ]
        if self._command_registry is not None and messages:
            messages = self._command_registry.intercept_messages(messages)
        return messages

    def send(self, message: OutboundMessage) -> None:
        """Send an answer to ``message.recipient_id``, as several messages if it is long."""
        answer = parse_markdown(message.text)
        for text, entities in split_text(answer, _MAX_TEXT, _with_entities):
            params: dict[str, Any] = {"chat_id": message.recipient_id, "text": text}
            if entities:
                try:
                    self._call("sendMessage", {**params, "entities": entities})
                    continue
                except TelegramError as exc:
                    if exc.http_status != HTTPStatus.BAD_REQUEST:
                        raise
                    logger.warning("Telegram rejected a formatted message; sending it plain")
            self._call("sendMessage", params)


def _with_entities(part: StyledText) -> tuple[tuple[str, list[dict[str, Any]]], int]:
    """Return a text with Telegram's description of its styles, and its length."""
    entities: list[dict[str, Any]] = []
    for span in part.spans:
        entity: dict[str, Any] = {
            "type": _ENTITY_TYPES[span.style],
            "offset": utf16_length(part.text[: span.start]),
            "length": utf16_length(part.text[span.start : span.end]),
        }
        entities.append({**entity, "url": span.url} if span.url else entity)
    return (part.text, entities), utf16_length(part.text)
