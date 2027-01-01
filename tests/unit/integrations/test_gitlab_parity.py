"""Tests for GitLab self-hosted base URL, PAT fallback, pipelines, issues, and MR writes."""

from __future__ import annotations

from typing import Any

import httpx
import pytest

from hachi.core.agent import ToolRegistry
from hachi.core.llm import ToolCall
from hachi.integrations.gitlab.service import normalize_gitlab_base_url
from hachi.integrations.registry import NATIVE_INTEGRATIONS


class _StubApprover:
    """Deterministic ActionApprover for GitLab write tool tests."""

    def __init__(self, *, approved: bool, reason: str = "policy decision") -> None:
        self.approved = approved
        self.reason = reason
        self.calls: list[tuple[str, str, str]] = []

    def require(self, action: str, summary: str, detail: str = "") -> tuple[bool, str]:
        self.calls.append((action, summary, detail))
        return (self.approved, self.reason)


def _registry(
    monkeypatch: pytest.MonkeyPatch,
    approver: _StubApprover | None = None,
    *,
    base_url: str | None = None,
) -> ToolRegistry:
    monkeypatch.setenv("GITLAB_TOKEN", "glpat-test-token")
    if base_url is not None:
        monkeypatch.setenv("HACHI_GITLAB_BASE_URL", base_url)
    else:
        monkeypatch.delenv("HACHI_GITLAB_BASE_URL", raising=False)
    monkeypatch.setattr(
        "hachi.integrations.oauth_flow.OAuthTokenStore.load", lambda _self, _k: None
    )
    monkeypatch.setattr(
        "hachi.integrations.gitlab.service._load_vault_personal_token", lambda: None
    )
    entry = next(item for item in NATIVE_INTEGRATIONS if item.id == "gitlab")
    registry = ToolRegistry()
    for service in entry.services(approver):
        service.register_tools(registry)
    return registry


def _call(registry: ToolRegistry, name: str, payload: dict[str, Any]) -> str:
    return str(registry.execute(ToolCall(id="tc-1", name=name, input=payload)))


def test_normalize_gitlab_base_url_handles_root_and_api_v4_and_rejects_bad_urls() -> None:
    assert normalize_gitlab_base_url("https://gitlab.corp.example/") == (
        "https://gitlab.corp.example/api/v4"
    )
    assert normalize_gitlab_base_url("https://gitlab.corp.example/api/v4/") == (
        "https://gitlab.corp.example/api/v4"
    )
    with pytest.raises(ValueError, match="http:// or https://"):
        normalize_gitlab_base_url("ftp://gitlab.corp.example")
    with pytest.raises(ValueError, match="credentials"):
        normalize_gitlab_base_url("https://user:pass@gitlab.corp.example")


def test_self_hosted_base_url_and_pipelines_listing(monkeypatch: pytest.MonkeyPatch) -> None:
    captured: list[tuple[str, str, dict[str, Any] | None]] = []

    def _fake_request(method: str, url: str, **kwargs: Any) -> httpx.Response:
        captured.append((method, url, kwargs.get("params")))
        return httpx.Response(
            200,
            json=[
                {
                    "id": 501,
                    "status": "success",
                    "ref": "main",
                    "sha": "1234567890abcdef",
                    "updated_at": "2026-06-01T10:00:00Z",
                    "web_url": "https://gitlab.corp.example/org/app/-/pipelines/501",
                }
            ],
            request=httpx.Request(method, url),
        )

    monkeypatch.setattr(httpx, "request", _fake_request)
    reg = _registry(monkeypatch, base_url="https://gitlab.corp.example")
    out = _call(
        reg,
        "gitlab_list_pipelines",
        {"project": "org/app", "ref": "main", "status": "success", "limit": 5},
    )
    assert "#501 [success] ref=main (1234567)" in out
    assert captured == [
        (
            "GET",
            "https://gitlab.corp.example/api/v4/projects/org%2Fapp/pipelines",
            {"per_page": 5, "page": 1, "ref": "main", "status": "success"},
        )
    ]


def test_merge_request_changes_notes_and_reads(monkeypatch: pytest.MonkeyPatch) -> None:
    def _fake_request(method: str, url: str, **_kwargs: Any) -> httpx.Response:
        req = httpx.Request(method, url)
        if url.endswith("/merge_requests/9/changes"):
            return httpx.Response(
                200,
                json={
                    "changes": [
                        {
                            "new_path": "src/app.py",
                            "new_file": False,
                            "deleted_file": False,
                            "renamed_file": False,
                            "diff": "@@ -1 +1 @@\n-old\n+new",
                        }
                    ]
                },
                request=req,
            )
        if url.endswith("/merge_requests/9/notes"):
            return httpx.Response(
                200,
                json=[
                    {
                        "author": {"username": "alice"},
                        "created_at": "2026-06-01T11:00:00Z",
                        "body": "Looks good!",
                    }
                ],
                request=req,
            )
        raise AssertionError(f"Unexpected URL: {url}")

    monkeypatch.setattr(httpx, "request", _fake_request)
    reg = _registry(monkeypatch)
    changes = _call(reg, "gitlab_list_merge_request_changes", {"project": "org/app", "iid": 9})
    assert "- src/app.py [modified]" in changes
    assert "+new" in changes

    notes = _call(reg, "gitlab_list_merge_request_notes", {"project": "org/app", "iid": 9})
    assert "alice" in notes
    assert "Looks good!" in notes


@pytest.mark.parametrize(
    ("tool_name", "payload"),
    [
        (
            "gitlab_create_merge_request",
            {
                "project": "org/app",
                "title": "Add caching",
                "source_branch": "feat/cache",
                "target_branch": "main",
            },
        ),
        (
            "gitlab_comment_on_merge_request",
            {"project": "org/app", "iid": 9, "body": "Ship it"},
        ),
        ("gitlab_merge_merge_request", {"project": "org/app", "iid": 9, "squash": True}),
        (
            "gitlab_create_issue",
            {"project": "org/app", "title": "Fix timeout", "labels": ["bug"]},
        ),
        ("gitlab_comment_on_issue", {"project": "org/app", "iid": 4, "body": "Reproduced"}),
    ],
)
def test_gitlab_write_tools_enforce_action_approver(
    monkeypatch: pytest.MonkeyPatch,
    tool_name: str,
    payload: dict[str, Any],
) -> None:
    sent: list[tuple[str, str]] = []

    def _fake_request(method: str, url: str, **_kwargs: Any) -> httpx.Response:
        sent.append((method, url))
        return httpx.Response(
            200,
            json={"iid": 9, "title": "Ok", "state": "merged", "web_url": "https://gitlab.com/x"},
            request=httpx.Request(method, url),
        )

    monkeypatch.setattr(httpx, "request", _fake_request)

    denier = _StubApprover(approved=False, reason="blocked by policy")
    denied = _call(_registry(monkeypatch, approver=denier), tool_name, payload)
    assert "Action not approved: blocked by policy" in denied
    assert sent == []
    assert [call[0] for call in denier.calls] == [tool_name]

    unwired = _call(_registry(monkeypatch, approver=None), tool_name, payload)
    assert "Action not approved" in unwired
    assert sent == []

    approver = _StubApprover(approved=True)
    ok = _call(_registry(monkeypatch, approver=approver), tool_name, payload)
    assert "Action not approved" not in ok
    assert len(sent) == 1


def test_gitlab_issues_list_and_get(monkeypatch: pytest.MonkeyPatch) -> None:
    def _fake_request(method: str, url: str, **_kwargs: Any) -> httpx.Response:
        req = httpx.Request(method, url)
        if url.endswith("/projects/org%2Fapp/issues"):
            return httpx.Response(
                200,
                json=[
                    {
                        "iid": 4,
                        "title": "Fix timeout",
                        "state": "opened",
                        "author": {"username": "bob"},
                        "labels": ["bug", "p1"],
                        "web_url": "https://gitlab.com/org/app/-/issues/4",
                    }
                ],
                request=req,
            )
        if url.endswith("/projects/org%2Fapp/issues/4"):
            return httpx.Response(
                200,
                json={
                    "iid": 4,
                    "title": "Fix timeout",
                    "state": "opened",
                    "author": {"username": "bob"},
                    "labels": ["bug"],
                    "web_url": "https://gitlab.com/org/app/-/issues/4",
                    "description": "Occurs under heavy load.",
                },
                request=req,
            )
        raise AssertionError(f"Unexpected URL: {url}")

    monkeypatch.setattr(httpx, "request", _fake_request)
    reg = _registry(monkeypatch)
    listed = _call(reg, "gitlab_list_issues", {"project": "org/app", "labels": "bug"})
    assert "#4 Fix timeout [opened]" in listed
    assert "bug, p1" in listed

    detail = _call(reg, "gitlab_get_issue", {"project": "org/app", "iid": 4})
    assert "Occurs under heavy load." in detail
