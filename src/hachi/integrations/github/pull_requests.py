"""GitHub pull-request inspection and approval-gated write tools."""

from __future__ import annotations

from typing import TYPE_CHECKING

from hachi.integrations.github.service import GitHubService

if TYPE_CHECKING:
    from hachi.core.agent import ToolRegistry

_LIST_LIMIT = 100
_PATCH_PREVIEW_CHARS = 2_000
_MERGE_METHODS = frozenset({"merge", "squash", "rebase"})
_REVIEW_EVENTS = frozenset({"APPROVE", "REQUEST_CHANGES", "COMMENT"})


class GitHubPullRequests(GitHubService):
    """Read, create, comment on, and merge pull requests in a repository."""

    def list_pull_requests(
        self, owner: str, repo: str, state: str = "open", limit: int = 20
    ) -> str:
        """List pull requests in a repository."""
        if state not in {"open", "closed", "all"}:
            raise ValueError("state must be open, closed, or all.")
        limit = max(1, min(int(limit), _LIST_LIMIT))
        payload = self._get(
            f"/repos/{self.repository_slug(owner, repo)}/pulls",
            {"state": state, "per_page": limit, "page": 1, "sort": "updated", "direction": "desc"},
        )
        if not isinstance(payload, list):
            raise RuntimeError("GitHub returned an unexpected pull-request list.")
        if not payload:
            return "No pull requests found."
        return "\n\n".join(
            f"#{pr.get('number')} {pr.get('title', 'Untitled')} [{pr.get('state')}]\n"
            f"Author: {pr.get('user', {}).get('login', 'unknown')}\n"
            f"Head: {pr.get('head', {}).get('ref', 'unknown')} -> "
            f"Base: {pr.get('base', {}).get('ref', 'unknown')}\n"
            f"{pr.get('html_url', '')}"
            for pr in payload
            if isinstance(pr, dict)
        )

    def get_pull_request(self, owner: str, repo: str, number: int) -> str:
        """Read one pull request including its body and mergeability metadata."""
        if number < 1:
            raise ValueError("number must be a positive pull-request number.")
        payload = self._require_object(
            self._get(f"/repos/{self.repository_slug(owner, repo)}/pulls/{number}")
        )
        return (
            f"#{payload.get('number')} {payload.get('title', 'Untitled')}\n"
            f"State: {payload.get('state')}\n"
            f"Author: {payload.get('user', {}).get('login', 'unknown')}\n"
            f"Draft: {payload.get('draft', False)}\n"
            f"Mergeable: {payload.get('mergeable')}\n"
            f"Base: {payload.get('base', {}).get('ref', 'unknown')}\n"
            f"Head: {payload.get('head', {}).get('ref', 'unknown')}\n"
            f"URL: {payload.get('html_url', '')}\n\n"
            f"{payload.get('body') or 'No description.'}"
        )

    def list_pull_request_files(self, owner: str, repo: str, number: int, limit: int = 30) -> str:
        """List changed files and truncated patch diffs for a pull request."""
        if number < 1:
            raise ValueError("number must be a positive pull-request number.")
        limit = max(1, min(int(limit), _LIST_LIMIT))
        payload = self._get(
            f"/repos/{self.repository_slug(owner, repo)}/pulls/{number}/files",
            {"per_page": limit, "page": 1},
        )
        if not isinstance(payload, list):
            raise RuntimeError("GitHub returned an unexpected pull-request file list.")
        if not payload:
            return "No changed files found."
        blocks = []
        for item in payload:
            if not isinstance(item, dict):
                continue
            header = (
                f"- {item.get('filename', 'unknown')} [{item.get('status', 'modified')}] "
                f"(+{item.get('additions', 0)}/-{item.get('deletions', 0)})"
            )
            patch = item.get("patch")
            if isinstance(patch, str) and patch:
                snippet = patch[:_PATCH_PREVIEW_CHARS]
                if len(patch) > _PATCH_PREVIEW_CHARS:
                    snippet += "\n... (patch truncated)"
                blocks.append(f"{header}\n{snippet}")
            else:
                blocks.append(header)
        return "\n\n".join(blocks) if blocks else "No changed files found."

    def list_pull_request_comments(
        self, owner: str, repo: str, number: int, limit: int = 30
    ) -> str:
        """List conversation comments on a pull request."""
        if number < 1:
            raise ValueError("number must be a positive pull-request number.")
        limit = max(1, min(int(limit), _LIST_LIMIT))
        payload = self._get(
            f"/repos/{self.repository_slug(owner, repo)}/issues/{number}/comments",
            {"per_page": limit, "page": 1},
        )
        if not isinstance(payload, list):
            raise RuntimeError("GitHub returned an unexpected pull-request comment list.")
        if not payload:
            return "No comments found."
        return "\n\n".join(
            f"{item.get('user', {}).get('login', 'unknown')} "
            f"({item.get('created_at', 'unknown')}):\n"
            f"{item.get('body') or '(empty comment)'}"
            for item in payload
            if isinstance(item, dict)
        )

    def get_pull_request_checks(self, owner: str, repo: str, number: int, limit: int = 30) -> str:
        """Read CI check runs for a pull request's head commit."""
        if number < 1:
            raise ValueError("number must be a positive pull-request number.")
        slug = self.repository_slug(owner, repo)
        pr_doc = self._require_object(self._get(f"/repos/{slug}/pulls/{number}"))
        head = pr_doc.get("head")
        head_sha = head.get("sha") if isinstance(head, dict) else None
        if not isinstance(head_sha, str) or not head_sha:
            raise RuntimeError(f"Could not determine head commit SHA for PR #{number}.")

        limit = max(1, min(int(limit), _LIST_LIMIT))
        payload = self._require_object(
            self._get(
                f"/repos/{slug}/commits/{head_sha}/check-runs",
                {"per_page": limit, "page": 1},
            )
        )
        runs = payload.get("check_runs")
        if not isinstance(runs, list) or not runs:
            return f"No check runs found for PR #{number} ({head_sha[:7]})."
        lines = [f"Checks for PR #{number} ({head_sha[:7]}):"]
        for run in runs:
            if not isinstance(run, dict):
                continue
            status = str(run.get("status") or "unknown")
            conclusion = run.get("conclusion")
            state = f"{status}/{conclusion}" if conclusion else status
            url = run.get("html_url") or run.get("details_url") or ""
            suffix = f" - {url}" if url else ""
            lines.append(f"- {run.get('name', 'unnamed')} [{state}]{suffix}")
        return "\n".join(lines)

    def review_pull_request(
        self,
        owner: str,
        repo: str,
        number: int,
        event: str,
        body: str = "",
    ) -> str:
        """Submit a pull request review (approve, request changes, or comment) after approval."""
        if number < 1:
            raise ValueError("number must be a positive pull-request number.")
        normalized_event = event.strip().upper()
        if normalized_event not in _REVIEW_EVENTS:
            raise ValueError("event must be APPROVE, REQUEST_CHANGES, or COMMENT.")
        clean_body = body.strip()
        if normalized_event in {"REQUEST_CHANGES", "COMMENT"} and not clean_body:
            raise ValueError(f"body is required when submitting a {normalized_event} review.")
        slug = self.repository_slug(owner, repo)

        approved, reason = self.require_approval(
            action="github_review_pull_request",
            summary=f"Submit {normalized_event} review on PR #{number} in {slug}",
            detail=clean_body[:400],
        )
        if not approved:
            return f"Action not approved: {reason}"

        payload: dict[str, object] = {"event": normalized_event}
        if clean_body:
            payload["body"] = clean_body
        created = self._post(f"/repos/{slug}/pulls/{number}/reviews", payload)
        state = created.get("state") or normalized_event
        html_url = created.get("html_url", "")
        return f"Submitted {state} review on PR #{number} in {slug}." + (
            f"\n{html_url}" if html_url else ""
        )

    def create_pull_request(  # noqa: PLR0913 - tool schema parameters map directly to handler kwargs
        self,
        owner: str,
        repo: str,
        title: str,
        head: str,
        base: str,
        body: str = "",
        *,
        draft: bool = False,
    ) -> str:
        """Open a new pull request in a repository after user approval."""
        slug = self.repository_slug(owner, repo)
        clean_title = title.strip()
        if not clean_title:
            raise ValueError("title must not be empty.")
        clean_head = self.validate_ref(head, label="head")
        clean_base = self.validate_ref(base, label="base")

        approved, reason = self.require_approval(
            action="github_create_pull_request",
            summary=f"Create pull request '{clean_title}' in {slug} ({clean_head} -> {clean_base})",
            detail=body[:400],
        )
        if not approved:
            return f"Action not approved: {reason}"

        created = self._post(
            f"/repos/{slug}/pulls",
            {
                "title": clean_title,
                "head": clean_head,
                "base": clean_base,
                "body": body,
                "draft": draft,
            },
        )
        return (
            f"Created pull request #{created.get('number')} {created.get('title', clean_title)}\n"
            f"{created.get('html_url', '')}"
        )

    def comment_on_pull_request(self, owner: str, repo: str, number: int, body: str) -> str:
        """Post a comment on a pull request after user approval."""
        if number < 1:
            raise ValueError("number must be a positive pull-request number.")
        clean_body = body.strip()
        if not clean_body:
            raise ValueError("body must not be empty.")
        slug = self.repository_slug(owner, repo)

        approved, reason = self.require_approval(
            action="github_comment_on_pull_request",
            summary=f"Comment on pull request #{number} in {slug}",
            detail=clean_body[:400],
        )
        if not approved:
            return f"Action not approved: {reason}"

        created = self._post(f"/repos/{slug}/issues/{number}/comments", {"body": clean_body})
        return f"Posted comment on PR #{number} in {slug}.\n{created.get('html_url', '')}"

    def merge_pull_request(  # noqa: PLR0913 - tool schema parameters map directly to handler kwargs
        self,
        owner: str,
        repo: str,
        number: int,
        merge_method: str = "merge",
        commit_title: str = "",
    ) -> str:
        """Merge a pull request after user approval."""
        if number < 1:
            raise ValueError("number must be a positive pull-request number.")
        if merge_method not in _MERGE_METHODS:
            raise ValueError("merge_method must be merge, squash, or rebase.")
        slug = self.repository_slug(owner, repo)

        approved, reason = self.require_approval(
            action="github_merge_pull_request",
            summary=f"Merge pull request #{number} in {slug} using {merge_method}",
            detail=commit_title,
        )
        if not approved:
            return f"Action not approved: {reason}"

        payload: dict[str, object] = {"merge_method": merge_method}
        if commit_title.strip():
            payload["commit_title"] = commit_title.strip()
        result = self._put(f"/repos/{slug}/pulls/{number}/merge", payload)
        sha = str(result.get("sha", ""))[:7]
        message = result.get("message") or f"Merged pull request #{number}."
        return f"{message} ({sha})" if sha else str(message)

    def register_tools(self, registry: ToolRegistry) -> None:
        """Register pull-request read and gated write tools."""
        self._register_read_tools(registry)
        self._register_write_tools(registry)

    def _register_read_tools(self, registry: ToolRegistry) -> None:
        registry.register(
            {
                "name": "github_list_pull_requests",
                "description": "List pull requests in a GitHub repository.",
                "input_schema": {
                    "type": "object",
                    "properties": {
                        "owner": {"type": "string"},
                        "repo": {"type": "string"},
                        "state": {"type": "string", "enum": ["open", "closed", "all"]},
                        "limit": {"type": "integer", "minimum": 1, "maximum": _LIST_LIMIT},
                    },
                    "required": ["owner", "repo"],
                },
            },
            self.list_pull_requests,
        )
        registry.register(
            {
                "name": "github_get_pull_request",
                "description": (
                    "Read one pull request's metadata and description from a GitHub repository."
                ),
                "input_schema": {
                    "type": "object",
                    "properties": {
                        "owner": {"type": "string"},
                        "repo": {"type": "string"},
                        "number": {"type": "integer", "minimum": 1},
                    },
                    "required": ["owner", "repo", "number"],
                },
            },
            self.get_pull_request,
        )
        registry.register(
            {
                "name": "github_list_pull_request_files",
                "description": "List changed files and patch previews for a GitHub pull request.",
                "input_schema": {
                    "type": "object",
                    "properties": {
                        "owner": {"type": "string"},
                        "repo": {"type": "string"},
                        "number": {"type": "integer", "minimum": 1},
                        "limit": {"type": "integer", "minimum": 1, "maximum": _LIST_LIMIT},
                    },
                    "required": ["owner", "repo", "number"],
                },
            },
            self.list_pull_request_files,
        )
        registry.register(
            {
                "name": "github_list_pull_request_comments",
                "description": "List conversation comments on a GitHub pull request.",
                "input_schema": {
                    "type": "object",
                    "properties": {
                        "owner": {"type": "string"},
                        "repo": {"type": "string"},
                        "number": {"type": "integer", "minimum": 1},
                        "limit": {"type": "integer", "minimum": 1, "maximum": _LIST_LIMIT},
                    },
                    "required": ["owner", "repo", "number"],
                },
            },
            self.list_pull_request_comments,
        )
        registry.register(
            {
                "name": "github_get_pull_request_checks",
                "description": (
                    "Read CI check-run statuses and conclusions for a GitHub pull request."
                ),
                "input_schema": {
                    "type": "object",
                    "properties": {
                        "owner": {"type": "string"},
                        "repo": {"type": "string"},
                        "number": {"type": "integer", "minimum": 1},
                        "limit": {"type": "integer", "minimum": 1, "maximum": _LIST_LIMIT},
                    },
                    "required": ["owner", "repo", "number"],
                },
            },
            self.get_pull_request_checks,
        )

    def _register_write_tools(self, registry: ToolRegistry) -> None:
        registry.register(
            {
                "name": "github_create_pull_request",
                "description": (
                    "Create a new pull request in a GitHub repository. Requires user approval."
                ),
                "input_schema": {
                    "type": "object",
                    "properties": {
                        "owner": {"type": "string"},
                        "repo": {"type": "string"},
                        "title": {"type": "string"},
                        "head": {"type": "string"},
                        "base": {"type": "string"},
                        "body": {"type": "string"},
                        "draft": {"type": "boolean"},
                    },
                    "required": ["owner", "repo", "title", "head", "base"],
                },
            },
            self.create_pull_request,
        )
        registry.register(
            {
                "name": "github_comment_on_pull_request",
                "description": ("Post a comment on a GitHub pull request. Requires user approval."),
                "input_schema": {
                    "type": "object",
                    "properties": {
                        "owner": {"type": "string"},
                        "repo": {"type": "string"},
                        "number": {"type": "integer", "minimum": 1},
                        "body": {"type": "string"},
                    },
                    "required": ["owner", "repo", "number", "body"],
                },
            },
            self.comment_on_pull_request,
        )
        registry.register(
            {
                "name": "github_review_pull_request",
                "description": (
                    "Submit a formal pull request review (APPROVE, REQUEST_CHANGES, or COMMENT) "
                    "on GitHub. Requires user approval."
                ),
                "input_schema": {
                    "type": "object",
                    "properties": {
                        "owner": {"type": "string"},
                        "repo": {"type": "string"},
                        "number": {"type": "integer", "minimum": 1},
                        "event": {
                            "type": "string",
                            "enum": ["APPROVE", "REQUEST_CHANGES", "COMMENT"],
                        },
                        "body": {"type": "string"},
                    },
                    "required": ["owner", "repo", "number", "event"],
                },
            },
            self.review_pull_request,
        )
        registry.register(
            {
                "name": "github_merge_pull_request",
                "description": "Merge a GitHub pull request. Requires user approval.",
                "input_schema": {
                    "type": "object",
                    "properties": {
                        "owner": {"type": "string"},
                        "repo": {"type": "string"},
                        "number": {"type": "integer", "minimum": 1},
                        "merge_method": {
                            "type": "string",
                            "enum": ["merge", "squash", "rebase"],
                        },
                        "commit_title": {"type": "string"},
                    },
                    "required": ["owner", "repo", "number"],
                },
            },
            self.merge_pull_request,
        )
