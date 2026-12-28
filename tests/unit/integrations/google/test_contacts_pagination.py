"""BB-1462: contact search reads every page of the address book."""

from __future__ import annotations

from typing import Any

import pytest

from hachi.integrations.google.contacts import ContactsService


class _Google:
    """Serves the address book in pages, and can fail on a later one."""

    def __init__(self, *pages: list[str], fails_after: int | None = None) -> None:
        self.pages = pages
        self.fails_after = fails_after

    def get(self, url: str, params: dict[str, Any]) -> dict[str, Any]:
        assert url.endswith("/v1/people/me/connections")
        page = int(params.get("pageToken", 0))
        if page == self.fails_after:
            raise RuntimeError("503 from Google")
        more = {"nextPageToken": str(page + 1)} if page + 1 < len(self.pages) else {}
        return {"connections": [{"names": [{"displayName": n}]} for n in self.pages[page]], **more}


@pytest.fixture
def pages() -> list[list[str]]:
    return [["Amit Khan"], ["Ben"], ["Zoya Khan"]]


def _search(google: _Google, name: str) -> str:
    return ContactsService(client=google).search_contact(name)  # type: ignore[arg-type]


def test_matches_on_every_page_are_found(pages: list[list[str]]) -> None:
    result = _search(_Google(*pages), "khan")

    assert result.startswith("Found 2 match(es)")
    assert "Zoya Khan" in result


def test_a_later_page_that_fails_keeps_the_matches(pages: list[list[str]]) -> None:
    result = _search(_Google(*pages, fails_after=2), "khan")

    assert "Amit Khan" in result
    assert result.endswith("[The search stopped early, so there may be more: 503 from Google]")


def test_a_search_that_fails_without_a_match_is_an_error(pages: list[list[str]]) -> None:
    result = _search(_Google(*pages, fails_after=2), "zoya")

    assert result == "Failed to search Google Contacts: 503 from Google"
