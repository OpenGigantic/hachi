"""``hachi channel telegram`` and ``hachi channel whatsapp``, with only the network faked.

A scripted runner stands in for the agent, so a test decides how long a turn takes and how
it ends. Everything between the chat service and the agent is real.
"""

from __future__ import annotations

import http.client
import json
import threading
import urllib.parse
from collections.abc import Callable, Iterable
from pathlib import Path
from typing import Any

import httpx
import pytest
from typer.testing import CliRunner

import hachi.channels.whatsapp
from hachi.channels.whatsapp import WhatsAppWebhookServer
from hachi.cli.main import app

_WAIT_SECONDS = 5.0
_ME = "77"
_FRIEND = "78"

Turn = Callable[[str], str]


class _Agents:
    """Stands in for the agent sessions, and keeps what each turn was asked."""

    def __init__(self, turn: Turn) -> None:
        self._turn = turn
        self.asked: list[str] = []

    def __call__(self, _session_key: str, text: str) -> str:
        asked = text.partition("<<<UNTRUSTED_CONTENT_BEGIN>>>")[2]
        asked = asked.partition("<<<UNTRUSTED_CONTENT_END>>>")[0].strip().split("\n")[-1]
        self.asked.append(asked)
        return self._turn(asked)

    def interrupt(self) -> None:
        """Nothing to do: the turns of these tests end by themselves."""

    def shutdown(self) -> None:
        """Nothing to do."""


class _Service:
    """Telegram's Bot API and WhatsApp's Cloud API, as one server without a network.

    It keeps an update until a later one is asked for, as Telegram does. When every expected
    answer has arrived, or after a while, it presses Ctrl+C.
    """

    def __init__(self) -> None:
        self.sent: list[tuple[str, str]] = []
        self.before_stop: Callable[[], object] = lambda: True
        self._pushed: list[dict[str, Any]] = []
        self._updates: list[dict[str, Any]] = []
        self._expected = 0
        self._changed = threading.Condition()

    def push(self, *updates: dict[str, Any], expected: int) -> None:
        """Queue updates, and stop the bot after this many more answers."""
        for update in updates:
            self._pushed.append({"update_id": 100 + len(self._pushed), **update})
            self._updates.append(self._pushed[-1])
        self._expected = len(self.sent) + expected

    def repeat_all_updates(self) -> None:
        """Deliver every update again, also the confirmed ones."""
        self._updates = list(self._pushed)

    def wait_for(self, count: int) -> bool:
        with self._changed:
            return self._changed.wait_for(lambda: len(self.sent) >= count, _WAIT_SECONDS)

    def answer(self, request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        if request.url.path.endswith("/getUpdates"):
            self._updates = [u for u in self._updates if u["update_id"] >= body["offset"]]
            if not self._updates:
                self.wait_for(self._expected)
                self.before_stop()
                raise KeyboardInterrupt
            return httpx.Response(200, json={"ok": True, "result": self._updates})
        text = body["text"] if isinstance(body["text"], str) else body["text"]["body"]
        with self._changed:
            self.sent.append((str(body.get("chat_id") or body["to"]), text))
            self._changed.notify_all()
        return httpx.Response(200, json={"ok": True, "result": {}})


@pytest.fixture
def service(monkeypatch: pytest.MonkeyPatch, isolated_hachi_home: Path) -> _Service:  # noqa: ARG001
    service = _Service()
    client = httpx.Client
    monkeypatch.setattr(
        "httpx.Client",
        lambda **options: client(transport=httpx.MockTransport(service.answer), **options),
    )
    return service


def _use(monkeypatch: pytest.MonkeyPatch, turn: Turn) -> _Agents:
    agents = _Agents(turn)
    monkeypatch.setattr("hachi.channels.runner.GatewaySessionRunner", lambda: agents)
    return agents


def _text(chat: str, text: str) -> dict[str, Any]:
    return {"message": {"text": text, "chat": {"id": int(chat)}, "from": {"first_name": "P"}}}


def _run_telegram() -> str:
    arguments = ["channel", "telegram", "--token", "123:fake", "--allow", f"{_ME},{_FRIEND}"]
    return CliRunner().invoke(app, [*arguments, "--interval", "0"]).output


# ── one sender doesn't hold up another ──────────────────────────────────────


def test_a_long_turn_of_one_sender_does_not_hold_up_another(
    service: _Service, monkeypatch: pytest.MonkeyPatch
) -> None:
    """BB-427: a second person waited 12 seconds for a turn of 12 seconds."""

    def turn(text: str) -> str:
        if text == "long" and not service.wait_for(1):
            return "nobody else was answered meanwhile"
        return f"done: {text}"

    _use(monkeypatch, turn)
    service.push(_text(_ME, "long"), _text(_FRIEND, "quick"), expected=2)

    _run_telegram()

    assert service.sent == [(_FRIEND, "done: quick"), (_ME, "done: long")]


def test_the_messages_of_one_sender_are_answered_in_order(
    service: _Service, monkeypatch: pytest.MonkeyPatch
) -> None:
    agents = _use(monkeypatch, lambda text: f"done: {text}")
    texts = [f"message {number}" for number in range(8)]
    service.push(*(_text(_ME, text) for text in texts), expected=len(texts))

    _run_telegram()

    assert agents.asked == texts
    assert service.sent == [(_ME, f"done: {text}") for text in texts]


# ── a restart ───────────────────────────────────────────────────────────────


def _run_until_a_kill(service: _Service, monkeypatch: pytest.MonkeyPatch) -> _Agents:
    """Run the bot, and end it in the middle of the first turn."""
    started = threading.Event()

    def turn(_text: str) -> str:
        started.set()
        # In a thread this ends only the thread, which leaves the same traces as a kill.
        raise SystemExit(1)

    agents = _use(monkeypatch, turn)
    service.before_stop = lambda: started.wait(_WAIT_SECONDS)
    _run_telegram()
    service.before_stop = lambda: True
    return agents


@pytest.mark.filterwarnings("ignore::pytest.PytestUnhandledThreadExceptionWarning")
def test_a_restart_does_not_repeat_what_a_kill_interrupted(
    service: _Service, monkeypatch: pytest.MonkeyPatch
) -> None:
    """BB-428: after a kill, the bot did the last request again, with all its actions."""
    service.push(_text(_ME, "pay the bill"), expected=0)
    killed = _run_until_a_kill(service, monkeypatch)
    service.repeat_all_updates()  # As Telegram does if it got no confirmation.
    after = _use(monkeypatch, lambda text: f"done: {text}")
    service.push(_text(_FRIEND, "hello"), expected=2)

    _run_telegram()

    assert killed.asked == ["pay the bill"]
    assert after.asked == ["hello"]
    notice = dict(service.sent)[_ME]
    assert "was interrupted" in notice
    assert "Part of it may already be done" in notice


@pytest.mark.filterwarnings("ignore::pytest.PytestUnhandledThreadExceptionWarning")
def test_a_sender_hears_of_an_interruption_only_once(
    service: _Service, monkeypatch: pytest.MonkeyPatch
) -> None:
    service.push(_text(_ME, "pay the bill"), expected=0)
    _run_until_a_kill(service, monkeypatch)
    for _ in range(2):
        _use(monkeypatch, lambda text: f"done: {text}")
        service.push(expected=1)
        monkeypatch.setattr(f"{__name__}._WAIT_SECONDS", 0.2)
        _run_telegram()

    assert len(service.sent) == 1


# ── how a turn ended ────────────────────────────────────────────────────────


@pytest.mark.parametrize("reply", ["", " \n"])
def test_an_empty_answer_is_explained(
    service: _Service, monkeypatch: pytest.MonkeyPatch, reply: str
) -> None:
    """BB-429: an empty answer was sent as an empty message, which Telegram rejects."""
    _use(monkeypatch, lambda _text: reply)
    service.push(_text(_ME, "hello"), expected=1)

    _run_telegram()

    [(_, text)] = service.sent
    assert text.startswith("The model sent an empty reply. Send the message again")


def test_a_spending_limit_is_explained_without_a_marker(
    service: _Service, monkeypatch: pytest.MonkeyPatch
) -> None:
    """BB-429: the sender saw the marker that Hachi's own code reads."""
    _use(monkeypatch, lambda _text: "[BUDGET LIMIT REACHED] daily cost cap reached.")
    service.push(_text(_ME, "hello"), expected=1)

    _run_telegram()

    [(_, text)] = service.sent
    assert text == (
        "Hachi stopped before the task was finished, because it reached a spending limit. "
        "Daily cost cap reached."
    )


def test_a_failed_model_call_is_explained_in_the_words_of_the_provider(
    service: _Service, monkeypatch: pytest.MonkeyPatch
) -> None:
    """BB-429: the sender saw a Python dictionary."""
    import anthropic

    def turn(_text: str) -> str:
        body = {"type": "error", "error": {"type": "api_error", "message": "credit is too low"}}
        response = httpx.Response(400, request=httpx.Request("POST", "https://api.example"))
        raise anthropic.BadRequestError(f"Error code: 400 - {body}", response=response, body=body)

    _use(monkeypatch, turn)
    service.push(_text(_ME, "hello"), expected=1)

    _run_telegram()

    [(_, text)] = service.sent
    assert text.endswith(
        "something went wrong handling your message: "
        "The model provider answered with status 400: credit is too low"
    )


# ── what isn't a new text message ───────────────────────────────────────────


def _update(kind: str, **content: Any) -> dict[str, Any]:
    return {kind: {"chat": {"id": int(_ME)}, "from": {"first_name": "P"}, **content}}


@pytest.mark.parametrize(
    ("update", "answer"),
    [
        (_update("message", photo=[{}], caption="who is it?"), "the photo or its caption"),
        (_update("message", voice={}), "the voice message."),
        (_update("message", animation={}, document={}), "the animation."),
        (_update("message", sticker={}), "the sticker."),
        (_update("message", dice={"emoji": "🎲", "value": 4}), "the animated emoji."),
        (_update("edited_message", text="hello"), "You edited a message."),
    ],
    ids=["photo", "voice", "animation", "sticker", "dice", "edit"],
)
def test_a_sender_is_told_what_hachi_did_not_read(
    service: _Service, monkeypatch: pytest.MonkeyPatch, update: dict[str, Any], answer: str
) -> None:
    """BB-430: a photo, a voice message, and a sticker got no answer, and an edit ran again."""
    agents = _use(monkeypatch, lambda text: f"done: {text}")
    monkeypatch.setattr(f"{__name__}._WAIT_SECONDS", 1.0)
    service.push(update, expected=1)

    _run_telegram()

    [(_, text)] = service.sent
    assert answer in text
    assert agents.asked == []


def test_a_photo_and_a_text_are_answered_in_the_order_they_were_sent(
    service: _Service, monkeypatch: pytest.MonkeyPatch
) -> None:
    _use(monkeypatch, lambda text: f"done: {text}")
    service.push(_update("message", photo=[{}]), _text(_ME, "who is it?"), expected=2)

    _run_telegram()

    [(_, first), (_, second)] = service.sent
    assert "the photo" in first
    assert second == "done: who is it?"


def test_an_album_gets_one_answer(service: _Service, monkeypatch: pytest.MonkeyPatch) -> None:
    _use(monkeypatch, lambda text: f"done: {text}")
    photo = _update("message", photo=[{}], media_group_id="a1")
    service.push(photo, photo, photo, _text(_ME, "hello"), expected=2)

    _run_telegram()

    assert len(service.sent) == 2
    assert "the photo" in "".join(text for _, text in service.sent)


@pytest.mark.parametrize(
    "update",
    [_update("message", new_chat_members=[{}]), _update("edited_message", location={})],
    ids=["someone-joined", "live-location"],
)
def test_an_update_that_nobody_wrote_needs_no_answer(
    service: _Service, monkeypatch: pytest.MonkeyPatch, update: dict[str, Any]
) -> None:
    _use(monkeypatch, lambda text: f"done: {text}")
    service.push(update, _text(_ME, "hello"), expected=1)

    _run_telegram()

    assert service.sent == [(_ME, "done: hello")]


def test_square_brackets_in_a_message_do_not_stop_it(
    service: _Service, monkeypatch: pytest.MonkeyPatch
) -> None:
    """BB-430: a message such as ``[/b]`` failed in the console line, and got no answer."""
    _use(monkeypatch, lambda text: f"done: {text}")
    monkeypatch.setattr(f"{__name__}._WAIT_SECONDS", 1.0)
    service.push(_text(_ME, "what does [/b] mean?"), expected=1)

    output = _run_telegram()

    assert service.sent == [(_ME, "done: what does [/b] mean?")]
    assert "what does [/b] mean?" in output


def test_a_stranger_gets_the_refusal_and_no_turn(
    service: _Service, monkeypatch: pytest.MonkeyPatch
) -> None:
    agents = _use(monkeypatch, lambda text: f"done: {text}")
    service.push(_text("99", "let me in"), expected=1)

    _run_telegram()

    assert service.sent == [("99", "You're not authorized to use this assistant.")]
    assert agents.asked == []


# ── WhatsApp ────────────────────────────────────────────────────────────────


def _meta(message_id: str, **message: Any) -> tuple[str, bytes]:
    message = {"from": "15550001", "id": message_id, **message}
    change = {"value": {"messages": [message], "contacts": []}}
    body = {"object": "whatsapp_business_account", "entry": [{"changes": [change]}]}
    return "application/json", json.dumps(body).encode()


def _meta_text(message_id: str, text: str) -> tuple[str, bytes]:
    return _meta(message_id, type="text", text={"body": text})


def _twilio(message_id: str, **fields: str) -> tuple[str, bytes]:
    fields = {"From": "whatsapp:+15550001", "MessageSid": message_id, **fields}
    return "application/x-www-form-urlencoded", urllib.parse.urlencode(fields).encode()


def _run_whatsapp(
    monkeypatch: pytest.MonkeyPatch,
    deliveries: Iterable[tuple[str, bytes]],
    until: Callable[[], object],
    *,
    allow: str = "15550001,+15550001",
) -> list[int]:
    """Run the command, deliver each body, and stop the server when ``until`` returns."""
    statuses: list[int] = []

    class _Server(WhatsAppWebhookServer):
        def serve_forever(self, poll_interval: float = 0.05) -> None:
            client = threading.Thread(target=self._deliver)
            client.start()
            super().serve_forever(poll_interval)
            client.join()

        def _deliver(self) -> None:
            try:
                for content_type, body in deliveries:
                    host = ("127.0.0.1", self.server_address[1])
                    connection = http.client.HTTPConnection(*host, timeout=_WAIT_SECONDS)
                    connection.request("POST", "/", body, {"Content-Type": content_type})
                    statuses.append(connection.getresponse().status)
                    connection.close()
                until()
            finally:
                self.shutdown()

    monkeypatch.setattr(hachi.channels.whatsapp, "WhatsAppWebhookServer", _Server)
    monkeypatch.setenv("META_WHATSAPP_TOKEN", "fake")
    monkeypatch.setenv("META_WHATSAPP_PHONE_ID", "555")
    monkeypatch.setenv("HACHI_REST_ALLOW_PRIVATE", "true")  # No name lookup for the fake API.
    arguments = ["channel", "whatsapp", "--host", "127.0.0.1", "--port", "0", "--allow-unsigned"]
    result = CliRunner().invoke(app, [*arguments, "--allow", allow])
    assert result.exit_code == 0, result.output
    return statuses


def test_whatsapp_gets_its_confirmation_before_the_turn_ends(
    service: _Service, monkeypatch: pytest.MonkeyPatch
) -> None:
    """BB-426: the webhook answered only after the turn, so WhatsApp delivered again."""
    confirmed = threading.Event()

    def turn(_text: str) -> str:
        return "after" if confirmed.wait(1.0) else "before"

    _use(monkeypatch, turn)

    def until() -> None:
        confirmed.set()
        service.wait_for(1)

    statuses = _run_whatsapp(monkeypatch, [_meta_text("m1", "hello")], until)

    assert statuses == [200]
    assert service.sent == [("15550001", "after")]


@pytest.mark.parametrize(
    "delivery",
    [_meta_text("m1", "hello"), _twilio("m1", Body="hello")],
    ids=["meta", "twilio"],
)
def test_a_repeated_delivery_is_answered_once_also_after_a_restart(
    service: _Service, monkeypatch: pytest.MonkeyPatch, delivery: tuple[str, bytes]
) -> None:
    """BB-426: the same message was answered each time that WhatsApp delivered it."""
    agents = _use(monkeypatch, lambda text: f"done: {text}")

    _run_whatsapp(monkeypatch, [delivery, delivery], lambda: service.wait_for(1))
    _run_whatsapp(monkeypatch, [delivery, _meta_text("m2", "bye")], lambda: service.wait_for(2))

    assert agents.asked == ["hello", "bye"]
    assert [text for _, text in service.sent] == ["done: hello", "done: bye"]


@pytest.mark.parametrize(
    ("delivery", "answer"),
    [
        (_meta("m1", type="image", image={"caption": "who?"}), "the photo or its caption"),
        (_meta("m1", type="audio", audio={"voice": True}), "the voice message"),
        (_meta("m1", type="unsupported", unsupported={"type": "edit"}), "You edited a message."),
        (_meta("m1", type="edit", edit={}), "You edited a message."),
        (_twilio("m1", Body="who?", NumMedia="1"), "the attachment or its caption"),
    ],
    ids=["photo", "voice", "edit-unsupported", "edit", "twilio-media"],
)
def test_a_whatsapp_sender_is_told_what_hachi_did_not_read(
    service: _Service,
    monkeypatch: pytest.MonkeyPatch,
    delivery: tuple[str, bytes],
    answer: str,
) -> None:
    """BB-430: photos, voice messages, and edits got no answer."""
    agents = _use(monkeypatch, lambda text: f"done: {text}")
    monkeypatch.setattr(f"{__name__}._WAIT_SECONDS", 1.0)

    _run_whatsapp(monkeypatch, [delivery], lambda: service.wait_for(1))

    [(_, text)] = service.sent
    assert answer in text
    assert agents.asked == []


def test_a_reaction_needs_no_answer(service: _Service, monkeypatch: pytest.MonkeyPatch) -> None:
    _use(monkeypatch, lambda text: f"done: {text}")
    reaction = _meta("m1", type="reaction", reaction={"emoji": "👍"})

    _run_whatsapp(monkeypatch, [reaction, _meta_text("m2", "hello")], lambda: service.wait_for(1))

    assert service.sent == [("15550001", "done: hello")]


def test_a_number_allowed_with_a_plus_sign_may_write(
    service: _Service, monkeypatch: pytest.MonkeyPatch
) -> None:
    """BB-430: Meta sends numbers without the plus sign, and Hachi dropped those messages."""
    _use(monkeypatch, lambda text: f"done: {text}")
    monkeypatch.setattr(f"{__name__}._WAIT_SECONDS", 1.0)

    delivery = _meta_text("m1", "hello")
    _run_whatsapp(monkeypatch, [delivery], lambda: service.wait_for(1), allow="+15550001")

    assert service.sent == [("15550001", "done: hello")]
