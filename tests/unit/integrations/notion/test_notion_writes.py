"""BB-1506: everything written to Notion arrives, however long it is and wherever it goes."""

from __future__ import annotations

import json
from typing import Any

import httpx
import pytest

from hachi.integrations.notion.pages import NotionPages

LONG = "\n".join(f"- item {i}" for i in range(250))


class _FakeNotion:
    """Holds one page, and refuses what Notion refuses. It can also be busy, or stop working."""

    def __init__(self) -> None:
        self.blocks: list[dict[str, Any]] = []
        self.accepts = 1000
        self.title_column = "Name"
        self.busy_answers = 0

    def answer(self, request: httpx.Request) -> httpx.Response:
        if self.busy_answers:
            self.busy_answers -= 1
            return httpx.Response(429, headers={"Retry-After": "0"}, json={}, request=request)
        if len(request.content) > 500_000:
            return self._refuse("body is too large", request)
        body = json.loads(request.content)
        for name in body.get("properties", {}):
            if name not in ("title", self.title_column):
                return self._refuse(f"{name} is not a property that exists.", request)
        children = body["children"]
        if len(children) > 100:
            return self._refuse("body.children.length should be at most 100", request)
        parts = [part for b in children for part in [b[b["type"]].get("rich_text", [])]]
        if max(map(len, parts), default=0) > 100:
            return self._refuse("rich_text.length should be at most 100", request)
        if len(self.blocks) + len(children) > self.accepts:
            return self._refuse("service unavailable", request)
        self.blocks += children
        return httpx.Response(
            200, json={"id": "p1", "url": "https://notion.example/p1"}, request=request
        )

    @staticmethod
    def _refuse(message: str, request: httpx.Request) -> httpx.Response:
        error = {"code": "validation_error", "message": message}
        return httpx.Response(400, json=error, request=request)

    @property
    def texts(self) -> list[str]:
        return [
            "".join(part["text"]["content"] for part in block[block["type"]]["rich_text"])
            for block in self.blocks
        ]


@pytest.fixture
def notion(monkeypatch: pytest.MonkeyPatch) -> _FakeNotion:
    fake = _FakeNotion()
    monkeypatch.setattr(httpx.HTTPTransport, "handle_request", lambda _, r: fake.answer(r))
    return fake


class _AllowApprover:
    """Approver double for tests that exercise Notion write chunking after approval."""

    def require(self, action: str, summary: str, detail: str = "") -> tuple[bool, str]:
        del action, summary, detail
        return (True, "allowed in test")


def _pages() -> NotionPages:
    pages = NotionPages(approver=_AllowApprover())
    pages.api_key = "test-key"
    return pages


def test_a_long_new_page_is_complete(notion: _FakeNotion) -> None:
    result = _pages().create_page("parent", "page", "Notes", LONG)

    assert result.startswith("Successfully created")
    assert notion.texts == [f"item {i}" for i in range(250)]


def test_long_content_is_appended_completely(notion: _FakeNotion) -> None:
    result = _pages().append_to_page("p1", LONG)

    assert result.startswith("Successfully appended")
    assert notion.texts == [f"item {i}" for i in range(250)]


def test_a_long_line_is_not_cut(notion: _FakeNotion) -> None:
    _pages().append_to_page("p1", "- " + "x" * 5000)

    assert notion.texts == ["x" * 5000]
    assert all(
        len(t["text"]["content"]) <= 2000
        for t in notion.blocks[0]["bulleted_list_item"]["rich_text"]
    )


@pytest.mark.parametrize("character", ["x", "\u0915", "\U0001f600"])
def test_a_line_longer_than_one_block_is_not_cut(notion: _FakeNotion, character: str) -> None:
    result = _pages().append_to_page("p1", "- " + character * 250_000)

    assert result.startswith("Successfully appended")
    assert "".join(notion.texts) == character * 250_000


def test_long_paragraphs_in_hindi_stay_below_the_request_size(notion: _FakeNotion) -> None:
    paragraphs = ["\u0915" * 2000] * 150

    result = _pages().create_page("parent", "page", "Notes", "\n\n".join(paragraphs))

    assert result.startswith("Successfully created")
    assert notion.texts == paragraphs


def test_a_rate_limit_does_not_cut_the_page_short(notion: _FakeNotion) -> None:
    pages = _pages()
    pages.append_to_page("p1", "- first")
    notion.busy_answers = 2

    assert pages.append_to_page("p1", LONG).startswith("Successfully appended")
    assert len(notion.blocks) == 251


def test_a_page_that_is_cut_short_says_how_much_arrived(notion: _FakeNotion) -> None:
    notion.accepts = 200

    result = _pages().create_page("parent", "page", "Notes", LONG)

    assert "Created page 'Notes' (https://notion.example/p1), but not all of its content" in result
    assert "200 of 250 blocks were added" in result
    assert len(notion.blocks) == 200


def test_the_title_column_of_a_database_can_have_any_name(notion: _FakeNotion) -> None:
    notion.title_column = "Task"

    assert _pages().create_page("db", "database", "Buy milk", "").startswith("Successfully created")
