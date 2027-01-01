"""Tests for GitHub repository, pull-request, and issue tools."""

from __future__ import annotations

import base64
import subprocess
from typing import Any
from unittest.mock import MagicMock, patch

import httpx
import pytest

from hachi.integrations.github import (
    GitHubIntegrationHub,
    GitHubIssues,
    GitHubPullRequests,
    GitHubRepositories,
)
from hachi.integrations.github.repositories import _slug
from hachi.integrations.gitlab import GitLabIntegrationHub


class _FakeApprover:
    """Deterministic ActionApprover fake for testing gated GitHub write tools."""

    def __init__(self, *, approved: bool, reason: str = "ok") -> None:
        self.approved = approved
        self.reason = reason
        self.calls: list[tuple[str, str, str]] = []

    def require(self, action: str, summary: str, detail: str = "") -> tuple[bool, str]:
        self.calls.append((action, summary, detail))
        return (self.approved, self.reason)


class TestGitHubRepositoryValidation:
    def test_rejects_path_traversal_in_owner(self) -> None:
        with pytest.raises(ValueError):
            _slug("..", "repo")

    def test_rejects_slashes_in_repository(self) -> None:
        with pytest.raises(ValueError):
            _slug("owner", "repo/other")

    def test_rejects_empty_owner_or_repo(self) -> None:
        with pytest.raises(ValueError):
            _slug("", "repo")
        with pytest.raises(ValueError):
            _slug("owner", "")


class TestGitHubClient:
    def test_requires_connection(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.delenv("GITHUB_TOKEN", raising=False)
        monkeypatch.delenv("GH_TOKEN", raising=False)
        service = GitHubRepositories()
        from hachi.integrations.oauth_flow import OAuthTokenStore

        with (
            patch("hachi.integrations.github.service.gh_cli_token", return_value=None),
            patch.object(OAuthTokenStore, "load", return_value=None),
            patch(
                "hachi.integrations.github.service._load_vault_personal_token",
                return_value=None,
            ),
            pytest.raises(ValueError, match="not connected"),
        ):
            service._access_token()

    def test_prefers_gh_cli_token(self) -> None:
        service = GitHubRepositories()
        from hachi.integrations.oauth_flow import OAuthTokenStore

        with (
            patch("hachi.integrations.github.service.gh_cli_token", return_value="gh-cli-token"),
            patch.object(OAuthTokenStore, "load", return_value={"access_token": "oauth-token"}),
        ):
            assert service._access_token() == "gh-cli-token"

    def test_falls_back_to_oauth_when_gh_cli_is_absent(self) -> None:
        service = GitHubRepositories()
        from hachi.integrations.oauth_flow import OAuthTokenStore

        with (
            patch("hachi.integrations.github.service.gh_cli_token", return_value=None),
            patch.object(OAuthTokenStore, "load", return_value={"access_token": "oauth-token"}),
        ):
            assert service._access_token() == "oauth-token"

    def test_loads_token_from_secret_store_without_stale_cache(self) -> None:
        service = GitHubRepositories()
        from hachi.integrations.oauth_flow import OAuthTokenStore

        with (
            patch("hachi.integrations.github.service.gh_cli_token", return_value=None),
            patch.object(
                OAuthTokenStore,
                "load",
                side_effect=[
                    {"access_token": "first-token"},
                    {"access_token": "rotated-token"},
                ],
            ),
        ):
            assert service._access_token() == "first-token"
            assert service._access_token() == "rotated-token"

    def test_falls_back_to_vault_personal_token(self) -> None:
        service = GitHubRepositories()
        from hachi.integrations.oauth_flow import OAuthTokenStore

        with (
            patch("hachi.integrations.github.service.gh_cli_token", return_value=None),
            patch.object(OAuthTokenStore, "load", return_value=None),
            patch(
                "hachi.integrations.github.service._load_vault_personal_token",
                return_value="github_pat_vault",
            ),
        ):
            assert service._access_token() == "github_pat_vault"

    def test_falls_back_to_env_token(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setenv("GITHUB_TOKEN", "ghp_env_token")
        service = GitHubRepositories()
        from hachi.integrations.oauth_flow import OAuthTokenStore

        with (
            patch("hachi.integrations.github.service.gh_cli_token", return_value=None),
            patch.object(OAuthTokenStore, "load", return_value=None),
            patch(
                "hachi.integrations.github.service._load_vault_personal_token",
                return_value=None,
            ),
        ):
            assert service._access_token() == "ghp_env_token"

    def test_http_errors_surface_actionable_guidance(self) -> None:
        service = GitHubRepositories()
        response = httpx.Response(404, json={"message": "Not Found"})
        with (
            patch.object(service, "_access_token", return_value="tok"),
            patch("hachi.integrations.github.service.httpx.request", return_value=response) as req,
            pytest.raises(RuntimeError, match="private repositories"),
        ):
            service._get("/repos/acme/secret")
        assert req.call_args.kwargs["follow_redirects"] is False


class TestGhCliToken:
    def test_returns_none_when_gh_is_not_installed(self) -> None:
        from hachi.integrations.github import _gh_cli

        with patch("hachi.integrations.github._gh_cli.shutil.which", return_value=None):
            assert _gh_cli.gh_cli_token() is None

    def test_returns_token_when_gh_is_logged_in(self) -> None:
        from hachi.integrations.github import _gh_cli

        completed = subprocess.CompletedProcess(
            args=[], returncode=0, stdout="gho_token\n", stderr=""
        )
        with (
            patch("hachi.integrations.github._gh_cli.shutil.which", return_value="/usr/bin/gh"),
            patch(
                "hachi.integrations.github._gh_cli.subprocess.run", return_value=completed
            ) as run,
        ):
            assert _gh_cli.gh_cli_token() == "gho_token"
        assert run.call_args.args[0] == ["/usr/bin/gh", "auth", "token", "--hostname", "github.com"]
        assert "shell" not in run.call_args.kwargs

    def test_returns_none_when_gh_is_logged_out(self) -> None:
        from hachi.integrations.github import _gh_cli

        completed = subprocess.CompletedProcess(
            args=[], returncode=1, stdout="", stderr="not logged in"
        )
        with (
            patch("hachi.integrations.github._gh_cli.shutil.which", return_value="/usr/bin/gh"),
            patch("hachi.integrations.github._gh_cli.subprocess.run", return_value=completed),
        ):
            assert _gh_cli.gh_cli_token() is None

    def test_returns_none_when_gh_times_out(self) -> None:
        from hachi.integrations.github import _gh_cli

        with (
            patch("hachi.integrations.github._gh_cli.shutil.which", return_value="/usr/bin/gh"),
            patch(
                "hachi.integrations.github._gh_cli.subprocess.run",
                side_effect=subprocess.TimeoutExpired(cmd="gh", timeout=5),
            ),
        ):
            assert _gh_cli.gh_cli_token() is None


class TestGitHubRepositoryTools:
    def test_lists_repositories_with_bounded_limit(self) -> None:
        service = GitHubRepositories()
        service._get = MagicMock(
            return_value=[
                {
                    "full_name": "acme/api",
                    "visibility": "public",
                    "default_branch": "main",
                    "html_url": "https://github.com/acme/api",
                    "description": "API service",
                }
            ]
        )
        output = service.list_repositories(limit=999)
        assert "acme/api" in output
        assert "API service" in output
        service._get.assert_called_once_with(
            "/user/repos",
            {"visibility": "public", "sort": "updated", "per_page": 100, "page": 1},
        )

    def test_lists_private_and_all_repositories(self) -> None:
        service = GitHubRepositories()
        service._get = MagicMock(
            return_value=[
                {
                    "full_name": "acme/private-core",
                    "visibility": "private",
                    "default_branch": "main",
                    "html_url": "https://github.com/acme/private-core",
                    "description": "Internal repo",
                }
            ]
        )
        output = service.list_repositories(limit=10, visibility="all")
        assert "acme/private-core (private" in output
        service._get.assert_called_once_with(
            "/user/repos",
            {"visibility": "all", "sort": "updated", "per_page": 10, "page": 1},
        )

    def test_rejects_invalid_visibility(self) -> None:
        service = GitHubRepositories()
        with pytest.raises(ValueError, match="visibility"):
            service.list_repositories(visibility="internal")

    def test_lists_no_repositories(self) -> None:
        service = GitHubRepositories()
        service._get = MagicMock(return_value=[])
        assert service.list_repositories() == (
            "No public repositories were returned. Check your GitHub "
            "profile's public repository visibility."
        )
        service._get.assert_called_once_with(
            "/user/repos",
            {"visibility": "public", "sort": "updated", "per_page": 30, "page": 1},
        )

    def test_lists_directory_contents(self) -> None:
        service = GitHubRepositories()
        service._get = MagicMock(
            return_value=[
                {"type": "dir", "path": "src/hachi"},
                {"type": "file", "path": "src/main.py", "size": 128},
            ]
        )
        output = service.list_directory("acme", "api", "src", "main")
        assert "- [dir] src/hachi" in output
        assert "- [file] src/main.py (128 bytes)" in output
        service._get.assert_called_once_with("/repos/acme/api/contents/src", {"ref": "main"})

    def test_lists_commits_with_filters(self) -> None:
        service = GitHubRepositories()
        service._get = MagicMock(
            return_value=[
                {
                    "sha": "1234567890abcdef",
                    "commit": {
                        "message": "feat: add endpoint\n\ndetails",
                        "author": {"name": "Alice", "date": "2026-01-01T00:00:00Z"},
                    },
                }
            ]
        )
        output = service.list_commits("acme", "api", ref="main", path="src/app.py", limit=5)
        assert "1234567 feat: add endpoint" in output
        assert "Alice" in output
        service._get.assert_called_once_with(
            "/repos/acme/api/commits",
            {"per_page": 5, "page": 1, "sha": "main", "path": "src/app.py"},
        )

    def test_searches_code_scoped_to_repo(self) -> None:
        service = GitHubRepositories()
        service._get = MagicMock(
            return_value={
                "items": [
                    {
                        "path": "src/auth.py",
                        "html_url": "https://github.com/acme/api/blob/main/src/auth.py",
                        "repository": {"full_name": "acme/api"},
                    }
                ]
            }
        )
        output = service.search_code("OAuthTokenStore", owner="acme", repo="api", limit=5)
        assert "acme/api: src/auth.py" in output
        service._get.assert_called_once_with(
            "/search/code",
            {"q": "OAuthTokenStore repo:acme/api", "per_page": 5, "page": 1},
        )

    def test_search_code_rejects_partial_repo_scope(self) -> None:
        service = GitHubRepositories()
        with pytest.raises(ValueError, match="both owner and repo"):
            service.search_code("needle", owner="acme")

    def test_reads_base64_file_contents(self) -> None:
        source = "print('hachi')\n"
        encoded = base64.b64encode(source.encode()).decode()
        service = GitHubRepositories()
        service._get = MagicMock(
            return_value={
                "type": "file",
                "size": len(source),
                "encoding": "base64",
                "content": encoded,
                "path": "src/main.py",
            }
        )
        output = service.read_file("acme", "api", "src/main.py", "main")
        assert source in output
        service._get.assert_called_once_with(
            "/repos/acme/api/contents/src/main.py", {"ref": "main"}
        )

    def test_rejects_path_traversal(self) -> None:
        service = GitHubRepositories()
        with pytest.raises(ValueError, match="dot or parent"):
            service.read_file("acme", "api", "../secrets.env")

    def test_rejects_control_characters_in_path(self) -> None:
        service = GitHubRepositories()
        with pytest.raises(ValueError, match="control characters"):
            service.read_file("acme", "api", "src/\nsecrets.py")

    def test_rejects_absolute_paths_and_backslashes(self) -> None:
        service = GitHubRepositories()
        with pytest.raises(ValueError, match="relative"):
            service.read_file("acme", "api", "/etc/passwd")
        with pytest.raises(ValueError, match="relative"):
            service.read_file("acme", "api", "src\\\\secrets.py")

    def test_rejects_oversized_file_before_decoding(self) -> None:
        service = GitHubRepositories()
        service._get = MagicMock(return_value={"type": "file", "size": 200_001})
        with pytest.raises(ValueError, match="200 KB"):
            service.read_file("acme", "api", "large.txt")
        service._get.assert_called_once()

    def test_create_branch_fails_closed_without_approver(self) -> None:
        service = GitHubRepositories()
        service._post = MagicMock()
        result = service.create_branch("acme", "api", "feat/demo")
        assert "Action not approved" in result
        service._post.assert_not_called()

    def test_create_branch_when_approved(self) -> None:
        approver = _FakeApprover(approved=True)
        service = GitHubRepositories(approver=approver)
        service._get = MagicMock(
            side_effect=[
                {"default_branch": "main"},
                {"sha": "abcdef1234567890"},
            ]
        )
        service._post = MagicMock(return_value={"ref": "refs/heads/feat/demo"})
        result = service.create_branch("acme", "api", "feat/demo")
        assert "Created branch feat/demo" in result
        assert "abcdef1" in result
        service._post.assert_called_once_with(
            "/repos/acme/api/git/refs",
            {"ref": "refs/heads/feat/demo", "sha": "abcdef1234567890"},
        )
        assert approver.calls[0][0] == "github_create_branch"

    def test_create_or_update_file_requires_approval(self) -> None:
        approver = _FakeApprover(approved=False, reason="User denied")
        service = GitHubRepositories(approver=approver)
        service._put = MagicMock()
        result = service.create_or_update_file(
            "acme", "api", "README.md", "hello\n", "docs: update", "feat/docs"
        )
        assert "User denied" in result
        service._put.assert_not_called()

    def test_create_or_update_file_when_approved(self) -> None:
        approver = _FakeApprover(approved=True)
        service = GitHubRepositories(approver=approver)
        service._put = MagicMock(
            return_value={
                "commit": {
                    "sha": "9988776655",
                    "html_url": "https://github.com/acme/api/commit/9988776655",
                }
            }
        )
        result = service.create_or_update_file(
            "acme",
            "api",
            "docs/note.md",
            "hello\n",
            "docs: add note",
            "feat/docs",
            sha="oldsha",
        )
        assert "Committed docs/note.md" in result
        service._put.assert_called_once_with(
            "/repos/acme/api/contents/docs/note.md",
            {
                "message": "docs: add note",
                "content": base64.b64encode(b"hello\n").decode("ascii"),
                "branch": "feat/docs",
                "sha": "oldsha",
            },
        )


class TestGitHubPullRequestTools:
    def test_list_pull_requests(self) -> None:
        service = GitHubPullRequests()
        service._get = MagicMock(
            return_value=[
                {
                    "number": 12,
                    "title": "Add health endpoint",
                    "state": "open",
                    "user": {"login": "contributor"},
                    "head": {"ref": "feature/health"},
                    "base": {"ref": "main"},
                    "html_url": "https://github.com/acme/api/pull/12",
                }
            ]
        )
        output = service.list_pull_requests("acme", "api")
        assert "#12 Add health endpoint" in output
        assert "feature/health" in output

    def test_rejects_invalid_pull_request_state(self) -> None:
        service = GitHubPullRequests()
        with pytest.raises(ValueError, match="state"):
            service.list_pull_requests("acme", "api", state="merged")

    def test_get_pull_request_rejects_zero(self) -> None:
        service = GitHubPullRequests()
        with pytest.raises(ValueError, match="positive"):
            service.get_pull_request("acme", "api", 0)

    def test_list_pull_request_files_truncates_large_patch(self) -> None:
        service = GitHubPullRequests()
        service._get = MagicMock(
            return_value=[
                {
                    "filename": "src/app.py",
                    "status": "modified",
                    "additions": 10,
                    "deletions": 2,
                    "patch": "+x" * 1_500,
                }
            ]
        )
        output = service.list_pull_request_files("acme", "api", 12)
        assert "src/app.py [modified] (+10/-2)" in output
        assert "patch truncated" in output

    def test_list_pull_request_comments(self) -> None:
        service = GitHubPullRequests()
        service._get = MagicMock(
            return_value=[
                {
                    "user": {"login": "reviewer"},
                    "created_at": "2026-01-02T00:00:00Z",
                    "body": "Looks good.",
                }
            ]
        )
        output = service.list_pull_request_comments("acme", "api", 12)
        assert "reviewer" in output
        assert "Looks good." in output

    def test_create_pull_request_when_approved(self) -> None:
        approver = _FakeApprover(approved=True)
        service = GitHubPullRequests(approver=approver)
        service._post = MagicMock(
            return_value={
                "number": 45,
                "title": "Add GitHub tools",
                "html_url": "https://github.com/acme/api/pull/45",
            }
        )
        output = service.create_pull_request(
            "acme",
            "api",
            "Add GitHub tools",
            "feat/github",
            "main",
            body="Summary",
            draft=True,
        )
        assert "#45 Add GitHub tools" in output
        service._post.assert_called_once_with(
            "/repos/acme/api/pulls",
            {
                "title": "Add GitHub tools",
                "head": "feat/github",
                "base": "main",
                "body": "Summary",
                "draft": True,
            },
        )

    def test_comment_and_merge_pull_request_gated(self) -> None:
        denied = GitHubPullRequests(approver=_FakeApprover(approved=False, reason="Blocked"))
        denied._post = MagicMock()
        denied._put = MagicMock()
        assert "Blocked" in denied.comment_on_pull_request("acme", "api", 5, "LGTM")
        assert "Blocked" in denied.merge_pull_request("acme", "api", 5, merge_method="squash")
        denied._post.assert_not_called()
        denied._put.assert_not_called()

        approved = GitHubPullRequests(approver=_FakeApprover(approved=True))
        approved._put = MagicMock(return_value={"sha": "fedcba9876", "message": "Merged"})
        result = approved.merge_pull_request("acme", "api", 5, merge_method="squash")
        assert "Merged (fedcba9)" == result
        approved._put.assert_called_once_with(
            "/repos/acme/api/pulls/5/merge", {"merge_method": "squash"}
        )


class TestGitHubIssueTools:
    def test_list_issues_excludes_pull_requests(self) -> None:
        service = GitHubIssues()
        service._get = MagicMock(
            return_value=[
                {
                    "number": 1,
                    "title": "Real bug",
                    "state": "open",
                    "user": {"login": "alice"},
                    "labels": [{"name": "bug"}],
                    "html_url": "https://github.com/acme/api/issues/1",
                },
                {
                    "number": 2,
                    "title": "A pull request",
                    "state": "open",
                    "pull_request": {"url": "https://api.github.com/repos/acme/api/pulls/2"},
                },
            ]
        )
        output = service.list_issues("acme", "api", labels="bug")
        assert "#1 Real bug" in output
        assert "Labels: bug" in output
        assert "A pull request" not in output

    def test_get_issue_and_comments(self) -> None:
        service = GitHubIssues()
        service._get = MagicMock(
            side_effect=[
                {
                    "number": 3,
                    "title": "Crash on startup",
                    "state": "open",
                    "user": {"login": "bob"},
                    "labels": [{"name": "priority"}],
                    "assignees": [{"login": "carol"}],
                    "html_url": "https://github.com/acme/api/issues/3",
                    "body": "Steps to reproduce",
                },
                [
                    {
                        "user": {"login": "carol"},
                        "created_at": "2026-01-03T00:00:00Z",
                        "body": "Investigating.",
                    }
                ],
            ]
        )
        issue = service.get_issue("acme", "api", 3)
        assert "Assignees: carol" in issue
        assert "Steps to reproduce" in issue
        comments = service.list_issue_comments("acme", "api", 3)
        assert "Investigating." in comments

    def test_create_comment_and_update_issue_when_approved(self) -> None:
        approver = _FakeApprover(approved=True)
        service = GitHubIssues(approver=approver)
        service._post = MagicMock(
            side_effect=[
                {
                    "number": 9,
                    "title": "Track metrics",
                    "html_url": "https://github.com/acme/api/issues/9",
                },
                {"html_url": "https://github.com/acme/api/issues/9#issuecomment-1"},
            ]
        )
        service._patch = MagicMock(
            return_value={
                "number": 9,
                "state": "closed",
                "html_url": "https://github.com/acme/api/issues/9",
            }
        )

        created = service.create_issue("acme", "api", "Track metrics", "Body", ["enhancement"])
        assert "#9 Track metrics" in created
        commented = service.comment_on_issue("acme", "api", 9, "Done")
        assert "Posted comment on issue #9" in commented
        updated = service.update_issue("acme", "api", 9, state="closed")
        assert "Updated issue #9 [closed]" in updated
        assert [c[0] for c in approver.calls] == [
            "github_create_issue",
            "github_comment_on_issue",
            "github_update_issue",
        ]

    def test_update_issue_requires_at_least_one_field(self) -> None:
        service = GitHubIssues(approver=_FakeApprover(approved=True))
        with pytest.raises(ValueError, match="at least one field"):
            service.update_issue("acme", "api", 9)


class TestProviderServiceRegistration:
    def test_github_hub_registers_all_read_and_write_tools(self) -> None:
        class Registry:
            def __init__(self) -> None:
                self.tools: set[str] = set()

            def register(self, schema: dict[str, Any], handler: object) -> None:
                self.tools.add(schema["name"])

        registry = Registry()
        GitHubIntegrationHub().register_tools(registry)  # type: ignore[arg-type]
        assert registry.tools == {
            "github_list_repositories",
            "github_get_repository",
            "github_list_branches",
            "github_list_directory",
            "github_read_file",
            "github_list_commits",
            "github_search_code",
            "github_create_branch",
            "github_create_or_update_file",
            "github_list_pull_requests",
            "github_get_pull_request",
            "github_list_pull_request_files",
            "github_list_pull_request_comments",
            "github_create_pull_request",
            "github_comment_on_pull_request",
            "github_merge_pull_request",
            "github_list_issues",
            "github_get_issue",
            "github_list_issue_comments",
            "github_create_issue",
            "github_comment_on_issue",
            "github_update_issue",
        }

    def test_gitlab_hub_registers_project_and_merge_request_tools(self) -> None:
        class Registry:
            def __init__(self) -> None:
                self.tools: set[str] = set()

            def register(self, schema: dict[str, Any], handler: object) -> None:
                self.tools.add(schema["name"])

        registry = Registry()
        GitLabIntegrationHub().register_tools(registry)  # type: ignore[arg-type]
        assert registry.tools == {
            "gitlab_list_projects",
            "gitlab_get_project",
            "gitlab_list_branches",
            "gitlab_read_file",
            "gitlab_list_pipelines",
            "gitlab_list_merge_requests",
            "gitlab_get_merge_request",
            "gitlab_list_merge_request_changes",
            "gitlab_list_merge_request_notes",
            "gitlab_create_merge_request",
            "gitlab_comment_on_merge_request",
            "gitlab_merge_merge_request",
            "gitlab_list_issues",
            "gitlab_get_issue",
            "gitlab_create_issue",
            "gitlab_comment_on_issue",
        }
