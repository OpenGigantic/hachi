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
import os
from pathlib import Path
from tempfile import mkstemp
from typing import TYPE_CHECKING, Any

import httpx

from hachi.channels.base import ChannelAdapter, InboundMessage, OutboundMessage
from hachi.core.errors import HachiError

if TYPE_CHECKING:
    from hachi.channels.telegram_commands import TelegramCommandRegistry

logger = logging.getLogger(__name__)

_API = "https://api.telegram.org/bot{token}/{method}"
# Safe URL template for logging; the token placeholder is never filled with the real value.
_API_LOG = "https://api.telegram.org/bot<redacted>/{method}"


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
            f"HTTP Error {rejected.status_code}: {rejected.reason_phrase}"
        ) from None


def parse_updates(updates: list[dict[str, Any]]) -> list[InboundMessage]:
    """Convert raw Telegram ``getUpdates`` results into InboundMessages.

    Ignores non-text updates (stickers, edits without text, etc.). Pure: no I/O.
    """
    messages: list[InboundMessage] = []
    for update in updates:
        payload = update.get("message") or update.get("edited_message")
        if not isinstance(payload, dict):
            continue
        text = payload.get("text")
        if not text:
            continue
        chat = payload.get("chat", {}) or {}
        sender = payload.get("from", {}) or {}
        messages.append(
            InboundMessage(
                channel="telegram",
                sender_id=str(chat.get("id", "")),
                text=str(text),
                sender_name=str(sender.get("username") or sender.get("first_name") or ""),
                message_id=str(update.get("update_id", "")),
            )
        )
    return messages


def latest_offset(updates: list[dict[str, Any]], current: int) -> int:
    """Return the next ``getUpdates`` offset given a batch (pure)."""
    if not updates:
        return current
    return max(int(u.get("update_id", current - 1)) for u in updates) + 1


def _load_persisted_offset(path: Path | None) -> int:
    """Load the persisted Telegram update offset from *path*, or 0 if absent/corrupt."""
    if path is None or not path.exists():
        return 0
    try:
        raw = path.read_text(encoding="utf-8").strip()
        value = int(raw)
    except (OSError, ValueError):
        logger.warning("Ignoring invalid Telegram offset file at %s", path)
        return 0
    return max(0, value)


def _save_persisted_offset(path: Path, offset: int) -> None:
    """Atomically write *offset* to *path* so restarts resume cleanly (BB-372)."""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = mkstemp(prefix=f".{path.name}.", dir=path.parent)
    tmp = Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(f"{offset}\n")
            fh.flush()
            os.fsync(fh.fileno())
        tmp.replace(path)
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise


class TelegramAdapter(ChannelAdapter):
    """Long-polling Telegram bot transport with optional persistent offset tracking."""

    name = "telegram"

    def __init__(
        self,
        token: str,
        *,
        timeout: int = 30,
        command_registry: TelegramCommandRegistry | None = None,
        offset_path: Path | None = None,
        defer_commit: bool = False,
    ) -> None:
        if not token:
            raise ValueError("Telegram bot token is required")
        self._token = token
        self._timeout = timeout
        self._offset_path = offset_path
        self._defer_commit = defer_commit
        self._offset = _load_persisted_offset(offset_path)
        self._pending_offset = self._offset
        self._committed_offset = self._offset
        self._command_registry = command_registry

    def commit_offset(self) -> None:
        """Persist the latest polled offset to disk after batch dispatch succeeds."""
        if self._offset_path is None or self._pending_offset <= self._committed_offset:
            return
        _save_persisted_offset(self._offset_path, self._pending_offset)
        self._committed_offset = self._pending_offset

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
        result = self._call("getUpdates", {"offset": self._offset, "timeout": self._timeout})
        if not result.get("ok", True):
            logger.warning(
                "Telegram getUpdates returned ok=false: %s", result.get("description", result)
            )
            return []
        updates = result.get("result", []) or []
        self._offset = latest_offset(updates, self._offset)
        self._pending_offset = self._offset
        if not self._defer_commit:
            self.commit_offset()
        messages = parse_updates(updates)
        if self._command_registry is not None and messages:
            messages = self._command_registry.intercept_messages(messages)
        return messages

    def send(self, message: OutboundMessage) -> None:
        max_len = 4096
        text = message.text
        for i in range(0, max(1, len(text)), max_len):
            self._call(
                "sendMessage", {"chat_id": message.recipient_id, "text": text[i : i + max_len]}
            )
