"""BB-1464: the Slack channel list follows Slack's pages instead of stopping at the first one."""

from __future__ import annotations

from typing import Any

import pytest

from hachi.integrations.slack.workspace import SlackWorkspace

ARCHIVED = {"name": "old", "id": "C0", "is_archived": True}


def _channels(*names: str) -> list[dict[str, Any]]:
    return [{"name": name, "id": f"C-{name}"} for name in names]


class _Slack:
    """Cuts pages the way Slack does: archived channels leave a page after it is cut."""

    def __init__(self, channels: list[dict[str, Any]], *, fails_on_page: int = 0) -> None:
        self.channels = channels
        self.fails_on_page = fails_on_page
        self.calls: list[dict[str, Any]] = []

    def __call__(self, endpoint: str, params: dict[str, Any]) -> dict[str, Any]:
        assert endpoint == "/conversations.list"
        self.calls.append(dict(params))
        if len(self.calls) == self.fails_on_page:
            raise RuntimeError("ratelimited")
        start = int(params.get("cursor", 0))
        end = start + params["limit"]
        return {
            "channels": [c for c in self.channels[start:end] if not c.get("is_archived")],
            "response_metadata": {"next_cursor": str(end) if end < len(self.channels) else ""},
        }


def _list(monkeypatch: pytest.MonkeyPatch, slack: _Slack, **arguments: int) -> str:
    workspace = SlackWorkspace.__new__(SlackWorkspace)
    monkeypatch.setattr(workspace, "_get", slack)
    return workspace.list_channels(**arguments)


def test_channels_after_a_page_of_archived_ones_are_listed(monkeypatch: pytest.MonkeyPatch) -> None:
    out = _list(monkeypatch, _Slack([ARCHIVED] * 450 + _channels("general", "support")))

    assert out.splitlines() == [
        "[Public] #general (ID: C-general)",
        "[Public] #support (ID: C-support)",
    ]


def test_the_limit_counts_the_channels_shown(monkeypatch: pytest.MonkeyPatch) -> None:
    slack = _Slack([ARCHIVED] * 60 + _channels(*(f"team-{n}" for n in range(300))))

    lines = _list(monkeypatch, slack, limit=250).splitlines()

    assert len(lines) == 251
    assert "#team-249 " in lines[249]
    assert lines[250] == "[More channels may exist. Raise limit to see them.]"


def test_a_full_list_carries_no_note(monkeypatch: pytest.MonkeyPatch) -> None:
    out = _list(monkeypatch, _Slack(_channels("a", "b")), limit=2)

    assert len(out.splitlines()) == 2


def test_a_later_page_that_fails_keeps_the_channels_already_read(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    slack = _Slack(_channels(*(f"team-{n}" for n in range(300))), fails_on_page=2)

    lines = _list(monkeypatch, slack, limit=300).splitlines()

    assert len(lines) == 201
    assert lines[200] == "[The list stops here because Slack failed: ratelimited]"


def test_a_first_page_that_fails_is_an_error(monkeypatch: pytest.MonkeyPatch) -> None:
    out = _list(monkeypatch, _Slack(_channels("a"), fails_on_page=1))

    assert out == "Failed to list Slack channels: ratelimited"


def test_an_endless_list_stops(monkeypatch: pytest.MonkeyPatch) -> None:
    slack = _Slack([ARCHIVED] * 100_000)

    assert "Stopped after 20 pages" in _list(monkeypatch, slack)
    assert len(slack.calls) == 20


@pytest.mark.parametrize("limit", [0, -1])
def test_a_limit_without_a_meaning_lists_the_usual_number(
    monkeypatch: pytest.MonkeyPatch, limit: int
) -> None:
    out = _list(monkeypatch, _Slack(_channels("a", "b")), limit=limit)

    assert len(out.splitlines()) == 2
