"""Slack Socket Mode outbound WebSocket listener for zero-tunnel inbound chat."""

from __future__ import annotations

import asyncio
import contextlib
import importlib
import json
import logging
from collections.abc import AsyncIterator, Callable
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Protocol
from urllib.parse import urlsplit

import httpx

from hachi.channels.base import ChannelAdapter, InboundMessage, MessageHandler
from hachi.core.errors import HachiError

if TYPE_CHECKING:
    from contextlib import AbstractAsyncContextManager

logger = logging.getLogger(__name__)

_SLACK_CONNECTIONS_OPEN_URL = "https://slack.com/api/apps.connections.open"
_IGNORED_SUBTYPES = frozenset(
    {
        "bot_message",
        "message_changed",
        "message_deleted",
        "channel_join",
        "channel_leave",
    }
)


class SlackSocketError(HachiError):
    """Raised when Slack Socket Mode negotiation or framing fails."""

    def __init__(self, detail: str) -> None:
        super().__init__(detail, code="channels.slack_socket_error", http_status=502)


class WebSocketConnection(Protocol):
    """Minimal async WebSocket connection contract for testability."""

    async def send(self, data: str) -> None:
        """Send one UTF-8 text frame."""

    def __aiter__(self) -> AsyncIterator[str | bytes]:
        """Yield incoming frames until the socket closes."""


WebSocketConnector = Callable[[str], "AbstractAsyncContextManager[WebSocketConnection]"]
SocketPoster = Callable[[str, dict[str, str]], tuple[int, str]]


@dataclass(frozen=True)
class SlackSocketEnvelope:
    """Parsed Slack Socket Mode envelope."""

    envelope_id: str | None
    message: InboundMessage | None
    disconnect: bool = False


def _default_open_poster(url: str, headers: dict[str, str]) -> tuple[int, str]:
    with httpx.Client(timeout=15.0, follow_redirects=False) as client:
        response = client.post(url, headers=headers)
        return response.status_code, response.text


def _default_ws_connector(url: str) -> AbstractAsyncContextManager[WebSocketConnection]:
    client_mod = importlib.import_module("websockets.asyncio.client")
    connect: Callable[[str], AbstractAsyncContextManager[WebSocketConnection]] = client_mod.connect
    return connect(url)


def open_socket_mode_url(
    app_token: str,
    *,
    poster: SocketPoster | None = None,
) -> str:
    """Request a fresh ``wss://`` URL from Slack ``apps.connections.open``."""
    token = app_token.strip()
    if not token:
        raise SlackSocketError("Slack Socket Mode requires an app-level token (SLACK_APP_TOKEN).")
    call = poster or _default_open_poster
    status, body = call(
        _SLACK_CONNECTIONS_OPEN_URL,
        {
            "Authorization": f"Bearer {token}",
            "Content-Type": "application/x-www-form-urlencoded",
        },
    )
    if status != 200:
        raise SlackSocketError(f"Slack apps.connections.open failed with HTTP {status}.")
    try:
        data = json.loads(body)
    except ValueError as exc:
        raise SlackSocketError(f"Invalid JSON from apps.connections.open: {exc}") from exc
    if not isinstance(data, dict) or not data.get("ok"):
        err = data.get("error", "unknown_error") if isinstance(data, dict) else "invalid_payload"
        raise SlackSocketError(f"Slack apps.connections.open rejected token: {err}")
    ws_url = str(data.get("url") or "").strip()
    parsed = urlsplit(ws_url)
    if parsed.scheme != "wss" or not parsed.hostname:
        raise SlackSocketError(f"Unexpected Socket Mode WebSocket URL: {ws_url!r}")
    return ws_url


def parse_slack_envelope(raw_frame: str | bytes) -> SlackSocketEnvelope:
    """Parse one Slack Socket Mode frame into an ACK id, optional message, or disconnect flag."""
    text = (
        raw_frame.decode("utf-8", errors="replace") if isinstance(raw_frame, bytes) else raw_frame
    )
    try:
        data = json.loads(text)
    except ValueError:
        return SlackSocketEnvelope(envelope_id=None, message=None)
    if not isinstance(data, dict):
        return SlackSocketEnvelope(envelope_id=None, message=None)

    raw_eid = data.get("envelope_id")
    envelope_id = raw_eid.strip() if isinstance(raw_eid, str) and raw_eid.strip() else None
    frame_type = str(data.get("type") or "")
    if frame_type == "disconnect":
        return SlackSocketEnvelope(envelope_id=envelope_id, message=None, disconnect=True)
    if frame_type != "events_api":
        return SlackSocketEnvelope(envelope_id=envelope_id, message=None)

    payload = data.get("payload")
    if not isinstance(payload, dict):
        return SlackSocketEnvelope(envelope_id=envelope_id, message=None)
    message = _extract_slack_message(payload)
    return SlackSocketEnvelope(envelope_id=envelope_id, message=message)


def _extract_slack_message(payload: dict[str, Any]) -> InboundMessage | None:
    event = payload.get("event")
    if not isinstance(event, dict):
        return None
    if event.get("type") not in {"message", "app_mention"}:
        return None
    if event.get("bot_id") or event.get("subtype") in _IGNORED_SUBTYPES:
        return None
    channel_id = str(event.get("channel") or "").strip()
    content = str(event.get("text") or "").strip()
    if not channel_id or not content:
        return None
    user_id = str(event.get("user") or "").strip()
    message_id = str(event.get("client_msg_id") or event.get("ts") or payload.get("event_id") or "")
    return InboundMessage(
        channel="slack",
        sender_id=channel_id,
        text=content,
        sender_name=user_id,
        message_id=message_id,
    )


@dataclass(frozen=True)
class SlackSocketCallbacks:
    """Optional observation callbacks for Slack Socket Mode events and errors."""

    on_message: Callable[[InboundMessage], None] | None = None
    on_error: Callable[[Exception], None] | None = None


class SlackSocketClient:
    """Outbound WebSocket client for Slack Socket Mode."""

    def __init__(
        self,
        app_token: str,
        adapter: ChannelAdapter,
        handler: MessageHandler,
        *,
        connector: WebSocketConnector | None = None,
        poster: SocketPoster | None = None,
    ) -> None:
        self._app_token = app_token
        self._adapter = adapter
        self._handler = handler
        self._connector = connector or _default_ws_connector
        self._poster = poster

    async def run_once(
        self,
        *,
        callbacks: SlackSocketCallbacks | None = None,
    ) -> bool:
        """Open one Socket Mode session and process frames until close or disconnect.

        Returns:
            True when Slack requested a clean reconnect via a ``disconnect`` frame.
        """
        ws_url = await asyncio.to_thread(open_socket_mode_url, self._app_token, poster=self._poster)
        reconnect_requested = False
        async with self._connector(ws_url) as ws:
            async for frame in ws:
                envelope = parse_slack_envelope(frame)
                if envelope.envelope_id:
                    await ws.send(json.dumps({"envelope_id": envelope.envelope_id}))
                if envelope.disconnect:
                    reconnect_requested = True
                    break
                if envelope.message is not None:
                    await self._deliver(envelope.message, callbacks)
        return reconnect_requested

    async def run_forever(
        self,
        *,
        stop_event: asyncio.Event | None = None,
        callbacks: SlackSocketCallbacks | None = None,
        reconnect_delay: float = 2.0,
    ) -> None:
        """Maintain a Slack Socket Mode session with bounded backoff until stopped."""
        stop = stop_event or asyncio.Event()
        delay = reconnect_delay
        while not stop.is_set():
            try:
                await self.run_once(callbacks=callbacks)
                delay = reconnect_delay
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001 - network drops reconnect after backoff
                logger.warning("Slack Socket Mode connection dropped: %s", exc)
                if callbacks and callbacks.on_error:
                    callbacks.on_error(exc)
            if stop.is_set():
                break
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(stop.wait(), timeout=delay)
            delay = min(delay * 2.0, 30.0)

    async def _deliver(
        self,
        message: InboundMessage,
        callbacks: SlackSocketCallbacks | None,
    ) -> None:
        try:
            if callbacks and callbacks.on_message:
                callbacks.on_message(message)
            reply = await asyncio.to_thread(self._handler.dispatch, message)
            if reply is not None:
                await asyncio.to_thread(self._adapter.send, reply)
        except Exception as exc:  # noqa: BLE001 - one failed reply must not stop the listener
            logger.warning("Slack Socket Mode dispatch failed: %s", exc)
            if callbacks and callbacks.on_error:
                callbacks.on_error(exc)
