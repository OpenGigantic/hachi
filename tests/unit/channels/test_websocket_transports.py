"""Unit tests for Slack Socket Mode and Discord Gateway WebSocket transports."""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any

import pytest
from typer.testing import CliRunner

from hachi.channels import (
    ChannelAdapter,
    ChannelRouter,
    DiscordGatewayClient,
    DiscordGatewayError,
    InboundMessage,
    OutboundMessage,
    SlackSocketClient,
    SlackSocketError,
)
from hachi.channels.discord_gateway import (
    build_identify_payload,
    build_resume_payload,
    fetch_discord_gateway_url,
    parse_discord_dispatch,
)
from hachi.channels.slack_socket import open_socket_mode_url, parse_slack_envelope
from hachi.cli.commands.channel import channel_app


class _FakeWebSocket:
    """In-memory WebSocket connection for deterministic protocol tests."""

    def __init__(self, incoming: list[str]) -> None:
        self._incoming = list(incoming)
        self.sent: list[dict[str, Any]] = []

    async def send(self, data: str) -> None:
        self.sent.append(json.loads(data))

    def __aiter__(self) -> AsyncIterator[str]:
        return self._iterate()

    async def _iterate(self) -> AsyncIterator[str]:
        for frame in self._incoming:
            yield frame
            await asyncio.sleep(0)


class _RecordingAdapter(ChannelAdapter):
    def __init__(self, name: str) -> None:
        self.name = name
        self.sent: list[OutboundMessage] = []

    def send(self, message: OutboundMessage) -> None:
        self.sent.append(message)

    def poll_once(self) -> list[InboundMessage]:
        return []


def test_slack_open_socket_mode_url_and_errors() -> None:
    def ok_poster(url: str, headers: dict[str, str]) -> tuple[int, str]:
        assert url.endswith("/apps.connections.open")
        assert headers["Authorization"] == "Bearer stub-slack-app-credential"
        return 200, json.dumps({"ok": True, "url": "wss://wss-primary.slack.com/link/?ticket=abc"})

    assert open_socket_mode_url("stub-slack-app-credential", poster=ok_poster).startswith("wss://")

    with pytest.raises(SlackSocketError):
        open_socket_mode_url("")

    def bad_poster(_url: str, _headers: dict[str, str]) -> tuple[int, str]:
        return 200, json.dumps({"ok": False, "error": "invalid_auth"})

    with pytest.raises(SlackSocketError):
        open_socket_mode_url("stub-slack-app-credential", poster=bad_poster)

    def insecure_poster(_url: str, _headers: dict[str, str]) -> tuple[int, str]:
        return 200, json.dumps({"ok": True, "url": "http://example.com/not-wss"})

    with pytest.raises(SlackSocketError):
        open_socket_mode_url("stub-slack-app-credential", poster=insecure_poster)


def test_parse_slack_envelope_filters_bots_and_handles_disconnect() -> None:
    # Human message extracts InboundMessage + envelope_id.
    human_frame = json.dumps(
        {
            "envelope_id": "env-1",
            "type": "events_api",
            "payload": {
                "event_id": "Ev1",
                "event": {
                    "type": "message",
                    "channel": "C123",
                    "user": "U456",
                    "text": "hello hachi",
                    "ts": "1700000000.000100",
                },
            },
        }
    )
    parsed = parse_slack_envelope(human_frame)
    assert parsed.envelope_id == "env-1"
    assert parsed.disconnect is False
    assert parsed.message is not None
    assert parsed.message.channel == "slack"
    assert parsed.message.sender_id == "C123"
    assert parsed.message.sender_name == "U456"
    assert parsed.message.text == "hello hachi"

    # Bot message still returns envelope_id for ACK but emits no InboundMessage.
    bot_frame = json.dumps(
        {
            "envelope_id": "env-2",
            "type": "events_api",
            "payload": {
                "event": {
                    "type": "message",
                    "channel": "C123",
                    "bot_id": "B999",
                    "text": "echo",
                }
            },
        }
    )
    bot_parsed = parse_slack_envelope(bot_frame)
    assert bot_parsed.envelope_id == "env-2"
    assert bot_parsed.message is None

    # Disconnect frame sets disconnect=True.
    disc = parse_slack_envelope(json.dumps({"type": "disconnect", "reason": "refresh_requested"}))
    assert disc.disconnect is True


def test_slack_socket_client_acks_and_dispatches_reply() -> None:
    frames = [
        json.dumps({"type": "hello"}),
        json.dumps(
            {
                "envelope_id": "ack-42",
                "type": "events_api",
                "payload": {
                    "event": {
                        "type": "app_mention",
                        "channel": "C777",
                        "user": "U111",
                        "text": "status report",
                        "ts": "1700000001.0",
                    }
                },
            }
        ),
        json.dumps({"type": "disconnect", "reason": "link_disabled"}),
    ]
    fake_ws = _FakeWebSocket(frames)
    connected_urls: list[str] = []

    @asynccontextmanager
    async def connector(url: str) -> AsyncIterator[_FakeWebSocket]:
        connected_urls.append(url)
        yield fake_ws

    adapter = _RecordingAdapter("slack")
    router = ChannelRouter(lambda _key, text: f"reply:{text}", allowlist=["C777"])
    client = SlackSocketClient(
        "stub-slack-app-credential",
        adapter,
        router,
        connector=connector,
        poster=lambda _u, _h: (200, json.dumps({"ok": True, "url": "wss://wss.slack.com/x"})),
    )

    reconnect = asyncio.run(client.run_once())
    assert reconnect is True
    assert connected_urls == ["wss://wss.slack.com/x"]
    assert fake_ws.sent == [{"envelope_id": "ack-42"}]
    assert len(adapter.sent) == 1
    assert adapter.sent[0].recipient_id == "C777"
    assert "status report" in adapter.sent[0].text


def test_discord_gateway_url_and_dispatch_parsing() -> None:
    url = fetch_discord_gateway_url(
        "stub-discord-bot-credential",
        getter=lambda _u, _h: (200, json.dumps({"url": "wss://gateway.discord.gg"})),
    )
    assert url == "wss://gateway.discord.gg?v=10&encoding=json"

    with pytest.raises(DiscordGatewayError):
        fetch_discord_gateway_url("")

    ident = build_identify_payload("stub-discord-bot-credential", intents=512)
    assert ident["op"] == 2
    assert ident["d"]["intents"] == 512

    resume = build_resume_payload("stub-discord-bot-credential", "sess-1", 12)
    assert resume == {
        "op": 6,
        "d": {"token": "stub-discord-bot-credential", "session_id": "sess-1", "seq": 12},
    }

    # Ignores bot authors and own bot user id.
    assert (
        parse_discord_dispatch(
            "MESSAGE_CREATE",
            {"channel_id": "99", "content": "hi", "author": {"id": "1", "bot": True}},
        )
        is None
    )
    assert (
        parse_discord_dispatch(
            "MESSAGE_CREATE",
            {"channel_id": "99", "content": "hi", "author": {"id": "BOT1"}},
            bot_user_id="BOT1",
        )
        is None
    )

    msg = parse_discord_dispatch(
        "MESSAGE_CREATE",
        {
            "id": "m-1",
            "channel_id": "99",
            "content": "ping hachi",
            "author": {"id": "U2", "username": "vikas", "bot": False},
        },
        bot_user_id="BOT1",
    )
    assert msg is not None
    assert msg.sender_id == "99"
    assert msg.sender_name == "vikas"
    assert msg.text == "ping hachi"


def test_discord_gateway_client_hello_identify_ready_and_reply() -> None:
    frames = [
        json.dumps({"op": 10, "d": {"heartbeat_interval": 60_000}}),
        json.dumps(
            {
                "op": 0,
                "s": 1,
                "t": "READY",
                "d": {
                    "session_id": "disc-sess-9",
                    "resume_gateway_url": "wss://resume.discord.gg",
                    "user": {"id": "BOT_SELF"},
                },
            }
        ),
        json.dumps(
            {
                "op": 0,
                "s": 2,
                "t": "MESSAGE_CREATE",
                "d": {
                    "id": "msg-200",
                    "channel_id": "CH_55",
                    "content": "hello from discord",
                    "author": {"id": "USER_1", "username": "alice", "bot": False},
                },
            }
        ),
        json.dumps({"op": 1, "d": None}),
        json.dumps({"op": 7, "d": None}),
    ]
    fake_ws = _FakeWebSocket(frames)
    connected: list[str] = []

    @asynccontextmanager
    async def connector(url: str) -> AsyncIterator[_FakeWebSocket]:
        connected.append(url)
        yield fake_ws

    adapter = _RecordingAdapter("discord")
    router = ChannelRouter(lambda _key, text: f"discord:{text}", allowlist=["CH_55"])
    client = DiscordGatewayClient(
        "stub-discord-bot-credential",
        adapter,
        router,
        connector=connector,
    )

    asyncio.run(
        client.run_once(
            getter=lambda _u, _h: (200, json.dumps({"url": "wss://gateway.discord.gg"}))
        )
    )
    assert connected == ["wss://gateway.discord.gg?v=10&encoding=json"]
    # First outbound frame is IDENTIFY (op 2); second is immediate heartbeat reply (op 1, d=2).
    assert fake_ws.sent[0]["op"] == 2
    assert fake_ws.sent[1] == {"op": 1, "d": 2}
    assert len(adapter.sent) == 1
    assert adapter.sent[0].recipient_id == "CH_55"
    assert "hello from discord" in adapter.sent[0].text

    # Second run_once automatically uses resume_gateway_url + OPCODE 6 RESUME.
    resume_ws = _FakeWebSocket([json.dumps({"op": 10, "d": {"heartbeat_interval": 60_000}})])

    @asynccontextmanager
    async def resume_connector(url: str) -> AsyncIterator[_FakeWebSocket]:
        connected.append(url)
        yield resume_ws

    client._connector = resume_connector
    asyncio.run(client.run_once())
    assert connected[-1] == "wss://resume.discord.gg?v=10&encoding=json"
    assert resume_ws.sent[0]["op"] == 6
    assert resume_ws.sent[0]["d"]["session_id"] == "disc-sess-9"
    assert resume_ws.sent[0]["d"]["seq"] == 2


def test_channel_cli_slack_and_discord_require_tokens() -> None:
    runner = CliRunner()
    slack_res = runner.invoke(
        channel_app, ["slack"], env={"SLACK_BOT_TOKEN": "", "SLACK_APP_TOKEN": ""}
    )
    assert slack_res.exit_code == 2
    discord_res = runner.invoke(channel_app, ["discord"], env={"DISCORD_BOT_TOKEN": ""})
    assert discord_res.exit_code == 2
