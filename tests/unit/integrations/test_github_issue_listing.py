"""github_list_issues returns issues even when pull requests fill GitHub's list."""

from __future__ import annotations

from typing import Any

import httpx
import pytest

from hachi.integrations.github import GitHubIssues


class _Repository:
    """Serves its entries in pages, issues and pull requests together, as GitHub does."""

    def __init__(self) -> None:
        self.entries: list[dict[str, Any]] = []
        self.pages_read: list[int] = []

    def add(self, kind: str, numbers: range) -> None:
        extra = {"pull_request": {}} if kind == "PR" else {}
        self.entries += [
            {"number": n, "title": f"{kind} {n}", "state": "open", **extra} for n in numbers
        ]

    def answer(self, request: httpx.Request) -> httpx.Response:
        size, page = (int(request.url.params[name]) for name in ("per_page", "page"))
        self.pages_read.append(page)
        shown = self.entries[(page - 1) * size : page * size]
        return httpx.Response(200, json=shown, request=request)


@pytest.fixture
def repository(monkeypatch: pytest.MonkeyPatch) -> _Repository:
    fake = _Repository()
    monkeypatch.setenv("GITHUB_TOKEN", "test-token")
    monkeypatch.setattr(httpx.HTTPTransport, "handle_request", lambda _, r: fake.answer(r))
    return fake


def _numbers(result: str) -> list[int]:
    return [int(line.split()[0][1:]) for line in result.splitlines() if line.startswith("#")]


def test_issues_behind_pull_requests_are_listed(repository: _Repository) -> None:
    """BB-1450: pull requests don't count toward the limit."""
    repository.add("PR", range(300, 150, -1))
    repository.add("Issue", range(150, 120, -1))

    result = GitHubIssues().list_issues("acme", "api", limit=20)

    assert _numbers(result) == list(range(150, 130, -1))


def test_reading_stops_when_the_limit_is_reached(repository: _Repository) -> None:
    repository.add("Issue", range(300, 0, -1))

    result = GitHubIssues().list_issues("acme", "api", limit=20)

    assert _numbers(result) == list(range(300, 280, -1))
    assert repository.pages_read == [1]


def test_an_issue_on_two_pages_is_listed_once(repository: _Repository) -> None:
    repository.add("PR", range(200, 101, -1))
    repository.add("Issue", range(101, 100, -1))
    repository.add("Issue", range(101, 99, -1))

    assert _numbers(GitHubIssues().list_issues("acme", "api")) == [101, 100]


def test_a_repository_with_only_pull_requests_has_no_issues(repository: _Repository) -> None:
    repository.add("PR", range(100, 0, -1))

    assert GitHubIssues().list_issues("acme", "api") == "No issues found."


def test_the_result_says_when_the_search_stopped_early(repository: _Repository) -> None:
    repository.add("PR", range(1500, 0, -1))

    result = GitHubIssues().list_issues("acme", "api")

    assert result.startswith("No issues found.")
    assert "Only the 1,000 most recently updated issues and pull requests were checked." in result
    assert repository.pages_read == list(range(1, 11))
