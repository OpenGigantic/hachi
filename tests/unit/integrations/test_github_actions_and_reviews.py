"""Tests for GitHub Actions runs, PR checks, PR reviews, branch deletion, and file blob SHA."""

from __future__ import annotations

import base64
import json
from typing import Any

import httpx
import pytest

from hachi.core.agent import ToolRegistry
from hachi.core.llm import ToolCall
from hachi.integrations.github import GitHubIntegrationHub


class _StubApprover:
    """Deterministic ActionApprover for GitHub write tool tests."""

    def __init__(self, *, approved: bool, reason: str = "policy decision") -> None:
        self.approved = approved
        self.reason = reason
        self.calls: list[tuple[str, str, str]] = []

    def require(self, action: str, summary: str, detail: str = "") -> tuple[bool, str]:
        self.calls.append((action, summary, detail))
        return (self.approved, self.reason)


def _build_registry(
    monkeypatch: pytest.MonkeyPatch,
    approver: _StubApprover | None = None,
) -> ToolRegistry:
    monkeypatch.setenv("GITHUB_TOKEN", "ghp_test_token")
    monkeypatch.setattr("hachi.integrations.github.service.gh_cli_token", lambda: None)
    registry = ToolRegistry()
    GitHubIntegrationHub(approver=approver).register_tools(registry)
    return registry


def _call(registry: ToolRegistry, name: str, payload: dict[str, Any]) -> str:
    return str(registry.execute(ToolCall(id="tc-1", name=name, input=payload)))


def test_read_file_includes_blob_sha_for_updates(monkeypatch: pytest.MonkeyPatch) -> None:
    encoded = base64.b64encode(b"hello world\n").decode("ascii")

    def _fake_request(method: str, url: str, **_kwargs: Any) -> httpx.Response:
        assert method == "GET"
        assert url.endswith("/repos/acme/app/contents/README.md")
        return httpx.Response(
            200,
            json={
                "type": "file",
                "path": "README.md",
                "sha": "e69de29bb2d1d6434b8b29ae775ad8c2e48c5391",
                "size": 12,
                "encoding": "base64",
                "content": encoded,
            },
            request=httpx.Request(method, url),
        )

    monkeypatch.setattr(httpx, "request", _fake_request)
    reg = _build_registry(monkeypatch)
    out = _call(reg, "github_read_file", {"owner": "acme", "repo": "app", "path": "README.md"})
    assert "SHA: e69de29bb2d1d6434b8b29ae775ad8c2e48c5391" in out
    assert "hello world" in out


def test_list_workflow_runs_filters_and_formats(monkeypatch: pytest.MonkeyPatch) -> None:
    captured: list[tuple[str, str, dict[str, Any] | None]] = []

    def _fake_request(method: str, url: str, **kwargs: Any) -> httpx.Response:
        captured.append((method, url, kwargs.get("params")))
        return httpx.Response(
            200,
            json={
                "workflow_runs": [
                    {
                        "id": 9001,
                        "name": "CI",
                        "display_title": "feat: add checks",
                        "status": "completed",
                        "conclusion": "success",
                        "head_branch": "main",
                        "updated_at": "2026-05-01T12:00:00Z",
                        "html_url": "https://github.com/acme/app/actions/runs/9001",
                    }
                ]
            },
            request=httpx.Request(method, url),
        )

    monkeypatch.setattr(httpx, "request", _fake_request)
    reg = _build_registry(monkeypatch)
    out = _call(
        reg,
        "github_list_workflow_runs",
        {"owner": "acme", "repo": "app", "branch": "main", "status": "completed", "limit": 5},
    )
    assert "#9001 CI [completed/success] on main: feat: add checks" in out
    assert "https://github.com/acme/app/actions/runs/9001" in out
    assert captured == [
        (
            "GET",
            "https://api.github.com/repos/acme/app/actions/runs",
            {"per_page": 5, "page": 1, "branch": "main", "status": "completed"},
        )
    ]

    with pytest.raises(ValueError, match="Unsupported workflow run status"):
        _call(
            reg,
            "github_list_workflow_runs",
            {"owner": "acme", "repo": "app", "status": "bogus"},
        )


def test_get_pull_request_checks_reads_head_sha_check_runs(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def _fake_request(method: str, url: str, **_kwargs: Any) -> httpx.Response:
        req = httpx.Request(method, url)
        if url.endswith("/repos/acme/app/pulls/12"):
            return httpx.Response(200, json={"head": {"sha": "abc1234567890"}}, request=req)
        if url.endswith("/repos/acme/app/commits/abc1234567890/check-runs"):
            return httpx.Response(
                200,
                json={
                    "check_runs": [
                        {
                            "name": "pytest",
                            "status": "completed",
                            "conclusion": "success",
                            "html_url": "https://github.com/acme/app/runs/1",
                        },
                        {
                            "name": "mypy",
                            "status": "in_progress",
                            "conclusion": None,
                        },
                    ]
                },
                request=req,
            )
        raise AssertionError(f"Unexpected URL: {url}")

    monkeypatch.setattr(httpx, "request", _fake_request)
    reg = _build_registry(monkeypatch)
    out = _call(
        reg, "github_get_pull_request_checks", {"owner": "acme", "repo": "app", "number": 12}
    )
    assert "Checks for PR #12 (abc1234):" in out
    assert "- pytest [completed/success] - https://github.com/acme/app/runs/1" in out
    assert "- mypy [in_progress]" in out


def test_review_pull_request_enforces_approval_and_posts_review(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    sent: list[tuple[str, str, dict[str, Any] | None]] = []

    def _fake_request(method: str, url: str, **kwargs: Any) -> httpx.Response:
        sent.append((method, url, kwargs.get("json")))
        return httpx.Response(
            200,
            json={
                "state": "APPROVED",
                "html_url": "https://github.com/acme/app/pull/7#pullrequestreview-1",
            },
            request=httpx.Request(method, url),
        )

    monkeypatch.setattr(httpx, "request", _fake_request)

    denier = _StubApprover(approved=False, reason="needs owner")
    denied_reg = _build_registry(monkeypatch, approver=denier)
    denied = _call(
        denied_reg,
        "github_review_pull_request",
        {"owner": "acme", "repo": "app", "number": 7, "event": "APPROVE"},
    )
    assert "Action not approved: needs owner" in denied
    assert sent == []
    assert [c[0] for c in denier.calls] == ["github_review_pull_request"]

    approver = _StubApprover(approved=True)
    ok_reg = _build_registry(monkeypatch, approver=approver)
    with pytest.raises(ValueError, match="body is required"):
        _call(
            ok_reg,
            "github_review_pull_request",
            {"owner": "acme", "repo": "app", "number": 7, "event": "REQUEST_CHANGES"},
        )
    assert sent == []

    approved = _call(
        ok_reg,
        "github_review_pull_request",
        {"owner": "acme", "repo": "app", "number": 7, "event": "APPROVE", "body": "LGTM"},
    )
    assert "Submitted APPROVED review on PR #7 in acme/app." in approved
    assert sent == [
        (
            "POST",
            "https://api.github.com/repos/acme/app/pulls/7/reviews",
            {"event": "APPROVE", "body": "LGTM"},
        )
    ]


def test_delete_branch_enforces_approval_and_encodes_ref(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    sent: list[tuple[str, str]] = []

    def _fake_request(method: str, url: str, **_kwargs: Any) -> httpx.Response:
        sent.append((method, url))
        return httpx.Response(204, content=b"", request=httpx.Request(method, url))

    monkeypatch.setattr(httpx, "request", _fake_request)

    unwired_reg = _build_registry(monkeypatch, approver=None)
    blocked = _call(
        unwired_reg,
        "github_delete_branch",
        {"owner": "acme", "repo": "app", "branch": "feat/old"},
    )
    assert "Action not approved" in blocked
    assert sent == []

    approver = _StubApprover(approved=True)
    ok_reg = _build_registry(monkeypatch, approver=approver)
    deleted = _call(
        ok_reg,
        "github_delete_branch",
        {"owner": "acme", "repo": "app", "branch": "feat/old"},
    )
    assert deleted == "Deleted branch feat/old in acme/app."
    assert sent == [("DELETE", "https://api.github.com/repos/acme/app/git/refs/heads/feat/old")]
    assert json.dumps(approver.calls[0][0]) == '"github_delete_branch"'
