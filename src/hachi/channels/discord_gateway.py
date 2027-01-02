"""Discord Gateway outbound WebSocket listener for zero-tunnel inbound chat."""

from __future__ import annotations

import asyncio
import contextlib
import importlib
import json
import logging
import sys
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any
from urllib.parse import urlsplit

import httpx

from hachi.channels.base import InboundMessage
from hachi.core.errors import HachiError

if TYPE_CHECKING:
    from collections.abc import Callable
    from contextlib import AbstractAsyncContextManager

    from hachi.channels.base import ChannelAdapter, MessageHandler
    from hachi.channels.slack_socket import WebSocketConnection, WebSocketConnector

    GatewayGetter = Callable[[str, dict[str, str]], tuple[int, str]]

logger = logging.getLogger(__name__)

_DISCORD_GATEWAY_BOT_URL = "https://discord.com/api/v10/gateway/bot"
_GATEWAY_QUERY = "v=10&encoding=json"

# Default intents: guilds, guild messages, direct messages, and message content.
DEFAULT_DISCORD_INTENTS = 1 | 512 | 4096 | 32768

_OP_DISPATCH = 0
_OP_HEARTBEAT = 1
_OP_IDENTIFY = 2
_OP_RESUME = 6
_OP_RECONNECT = 7
_OP_INVALID_SESSION = 9
_OP_HELLO = 10
_OP_HEARTBEAT_ACK = 11


class DiscordGatewayError(HachiError):
    """Raised when Discord Gateway discovery or handshake fails."""

    def __init__(self, detail: str) -> None:
        super().__init__(detail, code="channels.discord_gateway_error", http_status=502)


def _default_getter(url: str, headers: dict[str, str]) -> tuple[int, str]:
    with httpx.Client(timeout=15.0, follow_redirects=False) as client:
        response = client.get(url, headers=headers)
        return response.status_code, response.text


def _default_ws_connector(url: str) -> AbstractAsyncContextManager[WebSocketConnection]:
    client_mod = importlib.import_module("websockets.asyncio.client")
    connect: Callable[[str], AbstractAsyncContextManager[WebSocketConnection]] = client_mod.connect
    return connect(url)


def _append_gateway_query(base_url: str) -> str:
    stripped = base_url.rstrip("/")
    parsed = urlsplit(stripped)
    if parsed.scheme != "wss" or not parsed.hostname:
        raise DiscordGatewayError(f"Unexpected Discord Gateway URL: {base_url!r}")
    sep = "&" if parsed.query else "?"
    return f"{stripped}{sep}{_GATEWAY_QUERY}"


def fetch_discord_gateway_url(
    bot_token: str,
    *,
    getter: GatewayGetter | None = None,
) -> str:
    """Resolve the Discord Gateway WebSocket URL from ``GET /gateway/bot``."""
    token = bot_token.strip()
    if not token:
        raise DiscordGatewayError("Discord Gateway requires a bot token (DISCORD_BOT_TOKEN).")
    call = getter or _default_getter
    status, body = call(
        _DISCORD_GATEWAY_BOT_URL,
        {"Authorization": f"Bot {token}", "Accept": "application/json"},
    )
    if status != 200:
        raise DiscordGatewayError(f"Discord /gateway/bot failed with HTTP {status}.")
    try:
        data = json.loads(body)
    except ValueError as exc:
        raise DiscordGatewayError(f"Invalid JSON from Discord /gateway/bot: {exc}") from exc
    if not isinstance(data, dict) or not data.get("url"):
        raise DiscordGatewayError("Discord /gateway/bot response did not include a gateway url.")
    return _append_gateway_query(str(data["url"]))


def build_identify_payload(
    bot_token: str,
    *,
    intents: int = DEFAULT_DISCORD_INTENTS,
) -> dict[str, Any]:
    """Build a Discord Gateway Opcode 2 (IDENTIFY) payload."""
    return {
        "op": _OP_IDENTIFY,
        "d": {
            "token": bot_token,
            "intents": intents,
            "properties": {
                "os": sys.platform,
                "browser": "hachi",
                "device": "hachi",
            },
        },
    }


def build_resume_payload(bot_token: str, session_id: str, seq: int) -> dict[str, Any]:
    """Build a Discord Gateway Opcode 6 (RESUME) payload."""
    return {
        "op": _OP_RESUME,
        "d": {
            "token": bot_token,
            "session_id": session_id,
            "seq": seq,
        },
    }


def parse_discord_dispatch(
    event_type: str,
    data: dict[str, Any],
    *,
    bot_user_id: str = "",
) -> InboundMessage | None:
    """Convert a Discord ``MESSAGE_CREATE`` dispatch payload into an ``InboundMessage``."""
    if event_type != "MESSAGE_CREATE":
        return None
    author = data.get("author")
    if not isinstance(author, dict) or author.get("bot"):
        return None
    author_id = str(author.get("id") or "").strip()
    if bot_user_id and author_id == bot_user_id:
        return None
    channel_id = str(data.get("channel_id") or "").strip()
    content = str(data.get("content") or "").strip()
    if not channel_id or not content:
        return None
    sender_name = str(author.get("global_name") or author.get("username") or author_id)
    message_id = str(data.get("id") or "")
    return InboundMessage(
        channel="discord",
        sender_id=channel_id,
        text=content,
        sender_name=sender_name,
        message_id=message_id,
    )


@dataclass(frozen=True)
class DiscordGatewayCallbacks:
    """Optional observation callbacks for Discord Gateway events and errors."""

    on_message: Callable[[InboundMessage], None] | None = None
    on_error: Callable[[Exception], None] | None = None


@dataclass
class _SessionState:
    last_seq: int | None = None
    session_id: str = ""
    resume_url: str = ""
    bot_user_id: str = ""


class DiscordGatewayClient:
    """Outbound WebSocket client for the Discord v10 Gateway."""

    def __init__(
        self,
        bot_token: str,
        adapter: ChannelAdapter,
        handler: MessageHandler,
        *,
        intents: int = DEFAULT_DISCORD_INTENTS,
        connector: WebSocketConnector | None = None,
    ) -> None:
        self._bot_token = bot_token
        self._adapter = adapter
        self._handler = handler
        self._intents = intents
        self._connector = connector or _default_ws_connector
        self._state = _SessionState()

    async def run_once(
        self,
        *,
        getter: GatewayGetter | None = None,
        callbacks: DiscordGatewayCallbacks | None = None,
    ) -> None:
        """Connect once to the Discord Gateway, heartbeat, and dispatch messages until close."""
        ws_url = await self._resolve_ws_url(getter)
        heartbeat_task: asyncio.Task[None] | None = None
        try:
            async with self._connector(ws_url) as ws:
                async for raw_frame in ws:
                    frame = _decode_frame(raw_frame)
                    if frame is None:
                        continue
                    should_stop, heartbeat_task = await self._process_frame(
                        ws, frame, heartbeat_task, callbacks
                    )
                    if should_stop:
                        break
        finally:
            if heartbeat_task is not None:
                heartbeat_task.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await heartbeat_task

    async def _resolve_ws_url(self, getter: GatewayGetter | None) -> str:
        if self._state.resume_url and self._state.session_id and self._state.last_seq is not None:
            return _append_gateway_query(self._state.resume_url)
        return await asyncio.to_thread(fetch_discord_gateway_url, self._bot_token, getter=getter)

    async def _process_frame(
        self,
        ws: WebSocketConnection,
        frame: dict[str, Any],
        heartbeat_task: asyncio.Task[None] | None,
        callbacks: DiscordGatewayCallbacks | None,
    ) -> tuple[bool, asyncio.Task[None] | None]:
        seq = frame.get("s")
        if isinstance(seq, int):
            self._state.last_seq = seq
        op = frame.get("op")
        if op == _OP_HELLO:
            return False, await self._handle_hello(ws, frame, heartbeat_task)
        if op == _OP_HEARTBEAT:
            await ws.send(json.dumps({"op": _OP_HEARTBEAT, "d": self._state.last_seq}))
            return False, heartbeat_task
        if op == _OP_DISPATCH:
            await self._handle_dispatch(frame, callbacks)
            return False, heartbeat_task
        if op == _OP_RECONNECT:
            return True, heartbeat_task
        if op == _OP_INVALID_SESSION:
            if not frame.get("d"):
                self._state.session_id = ""
                self._state.resume_url = ""
            return True, heartbeat_task
        return False, heartbeat_task

    async def run_forever(
        self,
        *,
        stop_event: asyncio.Event | None = None,
        getter: GatewayGetter | None = None,
        callbacks: DiscordGatewayCallbacks | None = None,
        reconnect_delay: float = 2.0,
    ) -> None:
        """Maintain a Discord Gateway WebSocket session with backoff until stopped."""
        stop = stop_event or asyncio.Event()
        delay = reconnect_delay
        while not stop.is_set():
            try:
                await self.run_once(getter=getter, callbacks=callbacks)
                delay = reconnect_delay
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001 - network drops reconnect after backoff
                logger.warning("Discord Gateway connection dropped: %s", exc)
                if callbacks and callbacks.on_error:
                    callbacks.on_error(exc)
            if stop.is_set():
                break
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(stop.wait(), timeout=delay)
            delay = min(delay * 2.0, 30.0)

    async def _handle_hello(
        self,
        ws: WebSocketConnection,
        frame: dict[str, Any],
        existing_task: asyncio.Task[None] | None,
    ) -> asyncio.Task[None]:
        if existing_task is not None:
            existing_task.cancel()
        data = frame.get("d")
        interval_ms = (
            float(data.get("heartbeat_interval", 41250)) if isinstance(data, dict) else 41250.0
        )
        interval_s = max(interval_ms / 1000.0, 0.05)
        if self._state.session_id and self._state.last_seq is not None:
            handshake = build_resume_payload(
                self._bot_token, self._state.session_id, self._state.last_seq
            )
        else:
            handshake = build_identify_payload(self._bot_token, intents=self._intents)
        await ws.send(json.dumps(handshake))
        return asyncio.create_task(self._heartbeat_loop(ws, interval_s))

    async def _heartbeat_loop(self, ws: WebSocketConnection, interval_s: float) -> None:
        while True:
            await asyncio.sleep(interval_s)
            await ws.send(json.dumps({"op": _OP_HEARTBEAT, "d": self._state.last_seq}))

    async def _handle_dispatch(
        self,
        frame: dict[str, Any],
        callbacks: DiscordGatewayCallbacks | None,
    ) -> None:
        event_type = str(frame.get("t") or "")
        data = frame.get("d")
        if not isinstance(data, dict):
            return
        if event_type == "READY":
            self._state.session_id = str(data.get("session_id") or "")
            self._state.resume_url = str(data.get("resume_gateway_url") or "")
            user = data.get("user")
            if isinstance(user, dict):
                self._state.bot_user_id = str(user.get("id") or "")
            return
        message = parse_discord_dispatch(event_type, data, bot_user_id=self._state.bot_user_id)
        if message is None:
            return
        try:
            if callbacks and callbacks.on_message:
                callbacks.on_message(message)
            reply = await asyncio.to_thread(self._handler.dispatch, message)
            if reply is not None:
                await asyncio.to_thread(self._adapter.send, reply)
        except Exception as exc:  # noqa: BLE001 - one failed reply must not stop the bot
            logger.warning("Discord Gateway dispatch failed: %s", exc)
            if callbacks and callbacks.on_error:
                callbacks.on_error(exc)


def _decode_frame(raw_frame: str | bytes) -> dict[str, Any] | None:
    text = (
        raw_frame.decode("utf-8", errors="replace") if isinstance(raw_frame, bytes) else raw_frame
    )
    try:
        parsed = json.loads(text)
    except ValueError:
        return None
    return parsed if isinstance(parsed, dict) else None
