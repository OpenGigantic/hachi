"""run_polling routes each polled message, keeps going past failures, and stops on Ctrl+C."""

from __future__ import annotations

import pytest

import hachi.channels.polling
from hachi.channels import ChannelRouter, InboundMessage, OutboundMessage, run_polling


class ScriptedAdapter:
    """Returns each scripted batch from poll_once, raising scripted errors, then Ctrl+C.

    Sending to the recipient ``"unreachable"`` fails, as a platform outage would.
    """

    name = "scripted"

    def __init__(self, *steps: list[InboundMessage] | Exception) -> None:
        self._steps = list(steps)
        self.sent: list[OutboundMessage] = []

    def poll_once(self) -> list[InboundMessage]:
        if not self._steps:
            raise KeyboardInterrupt
        step = self._steps.pop(0)
        if isinstance(step, Exception):
            raise step
        return step

    def send(self, message: OutboundMessage) -> None:
        if message.recipient_id == "unreachable":
            raise RuntimeError("platform rejected the reply")
        self.sent.append(message)


def _reply(_session_key: str, text: str) -> str:
    return f"re: {text}"


def _message(sender: str, text: str) -> InboundMessage:
    return InboundMessage(channel="scripted", sender_id=sender, text=text)


def _run(
    adapter: ScriptedAdapter, monkeypatch: pytest.MonkeyPatch
) -> tuple[list[str], list[tuple[str, str]], list[float]]:
    seen: list[str] = []
    errors: list[tuple[str, str]] = []
    sleeps: list[float] = []
    monkeypatch.setattr(hachi.channels.polling, "sleep", sleeps.append)
    with pytest.raises(KeyboardInterrupt):
        run_polling(
            adapter,
            ChannelRouter(_reply, allowlist=["1", "2", "3", "unreachable"]),
            interval=2.5,
            on_message=lambda m: seen.append(m.sender_id),
            on_error=lambda stage, err: errors.append((stage, str(err))),
        )
    return seen, errors, sleeps


def test_each_polled_message_is_routed_and_answered(monkeypatch: pytest.MonkeyPatch) -> None:
    adapter = ScriptedAdapter([_message("1", "hello"), _message("2", "there")])

    seen, errors, sleeps = _run(adapter, monkeypatch)

    assert seen == ["1", "2"]
    assert [m.recipient_id for m in adapter.sent] == ["1", "2"]
    assert "hello" in adapter.sent[0].text
    assert errors == []
    assert sleeps == [2.5]


def test_a_failed_reply_is_reported_and_the_next_message_still_runs(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    adapter = ScriptedAdapter([_message("unreachable", "hi"), _message("2", "fine")])

    seen, errors, _sleeps = _run(adapter, monkeypatch)

    assert seen == ["unreachable", "2"]
    assert errors == [("dispatch", "platform rejected the reply")]
    assert [m.recipient_id for m in adapter.sent] == ["2"]


def test_a_failed_poll_is_reported_and_retried_after_the_interval(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    adapter = ScriptedAdapter(RuntimeError("network down"), [_message("3", "back")])

    seen, errors, sleeps = _run(adapter, monkeypatch)

    assert errors == [("poll", "network down")]
    assert seen == ["3"]
    assert sleeps == [2.5, 2.5]
