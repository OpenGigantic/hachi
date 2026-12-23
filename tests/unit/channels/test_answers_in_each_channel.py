"""Each channel sends a whole answer, however long, and shows its Markdown as styles."""

from __future__ import annotations

import json
from typing import Any

import httpx
import pytest

from hachi.channels import CHANNELS, ChannelAdapter, OutboundMessage
from hachi.channels.telegram import TelegramError
from hachi.channels.whatsapp import WhatsAppAdapter
from hachi.integrations.messaging.discord import DiscordSender
from hachi.integrations.messaging.slack import SlackSender
from hachi.integrations.messaging.whatsapp import WhatsAppSender

_LONG_ANSWER = " ".join(f"word{number:05d}" for number in range(900))
_MARKDOWN = "# Plan\n**Buy** milk, see [the list](https://example.com/a).\n* `rm -i`"


class _Posted:
    """Stands in for the HTTP call of a sender, and keeps each payload."""

    def __init__(self) -> None:
        self.payloads: list[dict[str, Any]] = []

    def __call__(
        self, _url: str, payload: dict[str, Any], _headers: dict[str, str]
    ) -> tuple[int, str]:
        self.payloads.append(payload)
        return 200, json.dumps({"ok": True})


def _meta(posted: _Posted) -> ChannelAdapter:
    return WhatsAppAdapter(
        WhatsAppSender(
            meta_token="t",  # noqa: S106
            meta_phone_number_id="1",
            poster=posted,
            allow_private=True,
        )
    )


def _twilio(posted: _Posted) -> ChannelAdapter:
    return WhatsAppAdapter(
        WhatsAppSender(
            twilio_account_sid="AC1",
            twilio_auth_token="t",  # noqa: S106
            twilio_from="+1555",
            poster=posted,
            allow_private=True,
        )
    )


def _slack(posted: _Posted) -> ChannelAdapter:
    return CHANNELS["slack"].adapter(SlackSender(bot_token="t", poster=posted))  # noqa: S106


def _discord(posted: _Posted) -> ChannelAdapter:
    return CHANNELS["discord"].adapter(DiscordSender(bot_token="t", poster=posted))  # noqa: S106


def _texts(posted: _Posted) -> list[str]:
    return [
        payload["text"]["body"]
        if isinstance(payload.get("text"), dict)
        else payload.get("text") or payload.get("Body") or payload["content"]
        for payload in posted.payloads
    ]


def _send(adapter: ChannelAdapter, text: str) -> None:
    adapter.send(OutboundMessage(channel=adapter.name, recipient_id="15550001", text=text))


@pytest.mark.parametrize(
    ("build", "limit"),
    [(_meta, 4096), (_twilio, 1600), (_slack, 4000), (_discord, 2000)],
    ids=["whatsapp-meta", "whatsapp-twilio", "slack", "discord"],
)
def test_a_long_answer_arrives_whole_in_messages_that_the_service_accepts(
    build: Any, limit: int
) -> None:
    """BB-425: WhatsApp and Discord cut a long answer, and Twilio rejects one."""
    posted = _Posted()

    _send(build(posted), _LONG_ANSWER)

    texts = _texts(posted)
    assert " ".join(texts) == _LONG_ANSWER
    assert max(len(text) for text in texts) <= limit


def test_the_whatsapp_tool_sends_a_long_text_whole() -> None:
    """BB-425: the tool reported a message as sent after it had cut it."""
    posted = _Posted()
    sender = WhatsAppSender(
        meta_token="t",  # noqa: S106
        meta_phone_number_id="1",
        poster=posted,
        allow_private=True,
    )

    sender.send(to="15550001", text=_LONG_ANSWER)

    assert " ".join(_texts(posted)) == _LONG_ANSWER


@pytest.mark.parametrize(
    ("build", "shown"),
    [
        (_meta, "*Plan*\n*Buy* milk, see the list (https://example.com/a).\n• `rm -i`"),
        (_slack, "*Plan*\n*Buy* milk, see <https://example.com/a|the list>.\n• `rm -i`"),
        (_discord, "**Plan**\n**Buy** milk, see [the list](https://example.com/a).\n• `rm -i`"),
    ],
    ids=["whatsapp", "slack", "discord"],
)
def test_markdown_is_written_with_the_symbols_of_the_service(build: Any, shown: str) -> None:
    """BB-429: WhatsApp showed the symbols of Markdown."""
    posted = _Posted()

    _send(build(posted), _MARKDOWN)

    assert _texts(posted) == [shown]


class _TelegramApi:
    """Stands in for Telegram's servers. It rejects what ``rejects`` returns a status for."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch, rejects: Any = lambda _body: 0) -> None:
        self.bodies: list[dict[str, Any]] = []
        self._rejects = rejects
        client = httpx.Client
        monkeypatch.setattr(
            "hachi.channels.telegram.httpx.Client",
            lambda **options: client(transport=httpx.MockTransport(self._answer), **options),
        )

    def _answer(self, request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        if status := self._rejects(body):
            return httpx.Response(status, json={"ok": False})
        self.bodies.append(body)
        return httpx.Response(200, json={"ok": True, "result": {}})


def _telegram() -> ChannelAdapter:
    return CHANNELS["telegram"].adapter("123:fake")


def test_telegram_gets_plain_text_and_its_styles(monkeypatch: pytest.MonkeyPatch) -> None:
    """BB-429: Telegram showed the symbols of Markdown."""
    api = _TelegramApi(monkeypatch)

    _send(_telegram(), "😀 **Buy** milk, see [the list](https://example.com/a).\n```\nrm -i\n```")

    assert api.bodies == [
        {
            "chat_id": "15550001",
            "text": "😀 Buy milk, see the list.\nrm -i",
            "entities": [
                {"type": "bold", "offset": 3, "length": 3},
                {"type": "text_link", "offset": 17, "length": 8, "url": "https://example.com/a"},
                {"type": "pre", "offset": 27, "length": 5},
            ],
        }
    ]


def test_telegram_gets_a_long_answer_whole(monkeypatch: pytest.MonkeyPatch) -> None:
    api = _TelegramApi(monkeypatch)

    _send(_telegram(), _LONG_ANSWER)

    assert " ".join(body["text"] for body in api.bodies) == _LONG_ANSWER
    assert max(len(body["text"]) for body in api.bodies) <= 4096


def test_telegram_gets_the_plain_text_when_it_rejects_the_styles(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    api = _TelegramApi(monkeypatch, rejects=lambda body: 400 if "entities" in body else 0)

    _send(_telegram(), "**Buy** milk")

    assert api.bodies == [{"chat_id": "15550001", "text": "Buy milk"}]


def test_a_message_that_telegram_rejects_for_another_reason_is_an_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    api = _TelegramApi(monkeypatch, rejects=lambda _body: 403)

    with pytest.raises(TelegramError, match="403"):
        _send(_telegram(), "**Buy** milk")
    assert api.bodies == []
