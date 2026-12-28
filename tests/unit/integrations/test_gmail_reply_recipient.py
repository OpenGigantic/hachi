"""A Gmail reply goes to the person who wrote, at the address their mail names."""

from __future__ import annotations

import base64
import email
from typing import Any

import pytest

from hachi.integrations.google.gmail import GmailService


class _FakeGmail:
    """Serves one thread and records what is sent."""

    def __init__(self, *messages: dict[str, Any]) -> None:
        self.messages = messages
        self.sent: list[dict[str, Any]] = []
        self.approvals: list[str] = []

    def require_approval(self, action: str, summary: str, detail: str = "") -> tuple[bool, str]:
        self.approvals.append(summary)
        return True, "ok"

    def get(self, endpoint: str, params: dict[str, Any] | None = None) -> dict[str, Any]:
        return {"messages": list(self.messages)}

    def post(self, endpoint: str, json_data: dict[str, Any], **_: Any) -> dict[str, Any]:
        self.sent.append(json_data)
        return {}

    @property
    def reply(self) -> email.message.Message:
        """The one message that was sent."""
        [sent] = self.sent
        return email.message_from_bytes(base64.urlsafe_b64decode(sent["raw"]))


def _message(label: str, **headers: str) -> dict[str, Any]:
    named = [{"name": k.replace("_", "-"), "value": v} for k, v in headers.items()]
    return {"labelIds": [label], "payload": {"headers": named}}


def _reply(gmail: _FakeGmail) -> str:
    return GmailService(client=gmail).reply_thread("t1", "Thanks!")  # type: ignore[arg-type]


FROM_ANA = _message("INBOX", From="Ana <ana@example.com>", Subject="Lunch", Message_ID="<1@x>")
FROM_SAM = _message("INBOX", From="Sam Lee <sam@example.com>", Subject="Dinner", Message_ID="<2@x>")
TO_SAM = _message("SENT", From="me@example.com", To="Sam Lee <sam@example.com>")


@pytest.mark.parametrize(
    "sender",
    [
        "Sam Lee <Sam@example.com>",
        '"Lee, Sam" <Sam@example.com>',
        "=?utf-8?q?S=C3=A1m?= <Sam@example.com>",
        "Sam@example.com",
    ],
)
def test_a_name_before_the_address_is_accepted(sender: str) -> None:
    """BB-1449: a From header can hold a name and an address."""
    gmail = _FakeGmail(_message("INBOX", From=sender))

    assert _reply(gmail) == "Successfully replied to thread t1."
    assert gmail.reply["To"] == "Sam@example.com"
    assert gmail.approvals == ["Reply to thread t1 (recipient: Sam@example.com)"]


@pytest.mark.parametrize(
    "messages",
    [
        pytest.param([FROM_SAM, TO_SAM], id="the user wrote last"),
        pytest.param([TO_SAM], id="only the user wrote"),
        pytest.param([FROM_SAM, _message("DRAFT", From="me@example.com")], id="a draft is last"),
    ],
)
def test_a_reply_never_goes_to_the_user(messages: list[dict[str, Any]]) -> None:
    """BB-1449: the newest message of a thread is often the user's own."""
    gmail = _FakeGmail(*messages)

    _reply(gmail)

    assert gmail.reply["To"] == "sam@example.com"


def test_the_last_message_is_the_one_that_is_answered() -> None:
    gmail = _FakeGmail(FROM_ANA, FROM_SAM)

    _reply(gmail)

    named = {name: gmail.reply[name] for name in ("To", "Subject", "In-Reply-To")}
    assert named == {"To": "sam@example.com", "Subject": "Re: Dinner", "In-Reply-To": "<2@x>"}


def test_reply_to_wins_over_from() -> None:
    """BB-1449: support desks and mailing lists take replies at another address."""
    gmail = _FakeGmail(
        _message("INBOX", From="Shop <noreply@example.com>", Reply_To="Help <ticket+7@example.com>")
    )

    _reply(gmail)

    assert gmail.reply["To"] == "ticket+7@example.com"


def test_a_follow_up_goes_to_everyone_the_user_wrote_to() -> None:
    gmail = _FakeGmail(_message("SENT", To='"Lee, Sam" <sam@example.com>, ana@example.com'))

    _reply(gmail)

    assert gmail.reply["To"] == "sam@example.com, ana@example.com"


def test_header_names_match_in_any_case() -> None:
    gmail = _FakeGmail(_message("INBOX", FROM="sam@example.com", Message_Id="<1@x.org>"))

    _reply(gmail)

    assert gmail.reply["To"] == "sam@example.com"
    assert gmail.reply["In-Reply-To"] == "<1@x.org>"


@pytest.mark.parametrize("sender", ["Sam Lee", "undisclosed-recipients:;", "a@b.com <c@d.com>"])
def test_a_header_without_a_clear_address_is_refused(sender: str) -> None:
    gmail = _FakeGmail(_message("INBOX", From=sender))

    assert _reply(gmail).startswith("Cannot reply to thread t1")
    assert gmail.sent == []
