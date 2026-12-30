"""GitHub issue inspection and approval-gated write tools."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from hachi.integrations.github.service import GitHubService

if TYPE_CHECKING:
    from hachi.core.agent import ToolRegistry

_LIST_LIMIT = 100
_MAX_LIST_PAGES = 10


def _label_names(raw_labels: object) -> str:
    """Format GitHub label objects into a comma-separated summary."""
    if not isinstance(raw_labels, list):
        return "(none)"
    names = [
        str(label.get("name"))
        for label in raw_labels
        if isinstance(label, dict) and label.get("name")
    ]
    return ", ".join(names) if names else "(none)"


class GitHubIssues(GitHubService):
    """Read, create, comment on, and update issues in a repository."""

    def list_issues(  # noqa: PLR0913 - tool schema parameters map directly to handler kwargs
        self,
        owner: str,
        repo: str,
        state: str = "open",
        labels: str = "",
        limit: int = 20,
    ) -> str:
        """List issues in a repository, excluding pull requests."""
        if state not in {"open", "closed", "all"}:
            raise ValueError("state must be open, closed, or all.")
        limit = max(1, min(int(limit), _LIST_LIMIT))
        params: dict[str, Any] = {"state": state, "sort": "updated", "direction": "desc"}
        if labels.strip():
            params["labels"] = labels.strip()
        issues, complete = self._recent_issues(self.repository_slug(owner, repo), params, limit)
        entries = [
            f"#{issue.get('number')} {issue.get('title', 'Untitled')} [{issue.get('state')}]\n"
            f"Author: {issue.get('user', {}).get('login', 'unknown')}\n"
            f"Labels: {_label_names(issue.get('labels'))}\n"
            f"{issue.get('html_url', '')}"
            for issue in issues
        ] or ["No issues found."]
        if not complete:
            checked = _MAX_LIST_PAGES * _LIST_LIMIT
            entries.append(
                f"Only the {checked:,} most recently updated issues and pull requests were checked."
            )
        return "\n\n".join(entries)

    def _recent_issues(
        self, slug: str, params: dict[str, Any], limit: int
    ) -> tuple[list[dict[str, Any]], bool]:
        """Read pages until they hold ``limit`` issues, since GitHub lists pull requests too.

        Returns:
            At most ``limit`` issues, and False when the page cap cut the search short.
        """
        issues: dict[Any, dict[str, Any]] = {}
        for page in range(1, _MAX_LIST_PAGES + 1):
            payload = self._get(
                f"/repos/{slug}/issues", {**params, "per_page": _LIST_LIMIT, "page": page}
            )
            if not isinstance(payload, list):
                raise RuntimeError("GitHub returned an unexpected issue list.")
            # An issue that changes between two pages can be on both.
            for item in payload:
                if isinstance(item, dict) and "pull_request" not in item:
                    issues[item.get("number")] = item
            if len(issues) >= limit or len(payload) < _LIST_LIMIT:
                return list(issues.values())[:limit], True
        return list(issues.values()), False

    def get_issue(self, owner: str, repo: str, number: int) -> str:
        """Read one issue including metadata, labels, and body."""
        if number < 1:
            raise ValueError("number must be a positive issue number.")
        payload = self._require_object(
            self._get(f"/repos/{self.repository_slug(owner, repo)}/issues/{number}")
        )
        assignees = payload.get("assignees")
        assignee_names = (
            ", ".join(
                str(user.get("login"))
                for user in assignees
                if isinstance(user, dict) and user.get("login")
            )
            if isinstance(assignees, list)
            else ""
        )
        return (
            f"#{payload.get('number')} {payload.get('title', 'Untitled')}\n"
            f"State: {payload.get('state')}\n"
            f"Author: {payload.get('user', {}).get('login', 'unknown')}\n"
            f"Labels: {_label_names(payload.get('labels'))}\n"
            f"Assignees: {assignee_names or '(none)'}\n"
            f"URL: {payload.get('html_url', '')}\n\n"
            f"{payload.get('body') or 'No description.'}"
        )

    def list_issue_comments(self, owner: str, repo: str, number: int, limit: int = 30) -> str:
        """List comments on an issue."""
        if number < 1:
            raise ValueError("number must be a positive issue number.")
        limit = max(1, min(int(limit), _LIST_LIMIT))
        payload = self._get(
            f"/repos/{self.repository_slug(owner, repo)}/issues/{number}/comments",
            {"per_page": limit, "page": 1},
        )
        if not isinstance(payload, list):
            raise RuntimeError("GitHub returned an unexpected issue comment list.")
        if not payload:
            return "No comments found."
        return "\n\n".join(
            f"{item.get('user', {}).get('login', 'unknown')} "
            f"({item.get('created_at', 'unknown')}):\n"
            f"{item.get('body') or '(empty comment)'}"
            for item in payload
            if isinstance(item, dict)
        )

    def create_issue(  # noqa: PLR0913 - tool schema parameters map directly to handler kwargs
        self,
        owner: str,
        repo: str,
        title: str,
        body: str = "",
        labels: list[str] | None = None,
    ) -> str:
        """Create a new issue in a repository after user approval."""
        slug = self.repository_slug(owner, repo)
        clean_title = title.strip()
        if not clean_title:
            raise ValueError("title must not be empty.")

        approved, reason = self.require_approval(
            action="github_create_issue",
            summary=f"Create issue '{clean_title}' in {slug}",
            detail=body[:400],
        )
        if not approved:
            return f"Action not approved: {reason}"

        payload: dict[str, object] = {"title": clean_title, "body": body}
        if labels:
            payload["labels"] = [str(label) for label in labels if str(label).strip()]
        created = self._post(f"/repos/{slug}/issues", payload)
        return (
            f"Created issue #{created.get('number')} {created.get('title', clean_title)}\n"
            f"{created.get('html_url', '')}"
        )

    def comment_on_issue(self, owner: str, repo: str, number: int, body: str) -> str:
        """Post a comment on an issue after user approval."""
        if number < 1:
            raise ValueError("number must be a positive issue number.")
        clean_body = body.strip()
        if not clean_body:
            raise ValueError("body must not be empty.")
        slug = self.repository_slug(owner, repo)

        approved, reason = self.require_approval(
            action="github_comment_on_issue",
            summary=f"Comment on issue #{number} in {slug}",
            detail=clean_body[:400],
        )
        if not approved:
            return f"Action not approved: {reason}"

        created = self._post(f"/repos/{slug}/issues/{number}/comments", {"body": clean_body})
        return f"Posted comment on issue #{number} in {slug}.\n{created.get('html_url', '')}"

    def update_issue(  # noqa: PLR0913 - tool schema parameters map directly to handler kwargs
        self,
        owner: str,
        repo: str,
        number: int,
        state: str = "",
        title: str = "",
        body: str = "",
        labels: list[str] | None = None,
    ) -> str:
        """Update an issue's state, title, body, or labels after user approval."""
        if number < 1:
            raise ValueError("number must be a positive issue number.")
        slug = self.repository_slug(owner, repo)
        patch: dict[str, object] = {}
        if state:
            if state not in {"open", "closed"}:
                raise ValueError("state must be open or closed.")
            patch["state"] = state
        if title.strip():
            patch["title"] = title.strip()
        if body:
            patch["body"] = body
        if labels is not None:
            patch["labels"] = [str(label) for label in labels if str(label).strip()]
        if not patch:
            raise ValueError("Provide at least one field to update (state, title, body, labels).")

        approved, reason = self.require_approval(
            action="github_update_issue",
            summary=f"Update issue #{number} in {slug}",
            detail=", ".join(sorted(patch)),
        )
        if not approved:
            return f"Action not approved: {reason}"

        updated = self._patch(f"/repos/{slug}/issues/{number}", patch)
        return (
            f"Updated issue #{updated.get('number', number)} [{updated.get('state', '')}]\n"
            f"{updated.get('html_url', '')}"
        )

    def register_tools(self, registry: ToolRegistry) -> None:
        """Register issue read and gated write tools."""
        self._register_read_tools(registry)
        self._register_write_tools(registry)

    def _register_read_tools(self, registry: ToolRegistry) -> None:
        registry.register(
            {
                "name": "github_list_issues",
                "description": "List issues in a GitHub repository (excluding pull requests).",
                "input_schema": {
                    "type": "object",
                    "properties": {
                        "owner": {"type": "string"},
                        "repo": {"type": "string"},
                        "state": {"type": "string", "enum": ["open", "closed", "all"]},
                        "labels": {"type": "string"},
                        "limit": {"type": "integer", "minimum": 1, "maximum": _LIST_LIMIT},
                    },
                    "required": ["owner", "repo"],
                },
            },
            self.list_issues,
        )
        registry.register(
            {
                "name": "github_get_issue",
                "description": "Read one GitHub issue's metadata, labels, and body.",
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
            self.get_issue,
        )
        registry.register(
            {
                "name": "github_list_issue_comments",
                "description": "List comments on a GitHub issue.",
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
            self.list_issue_comments,
        )

    def _register_write_tools(self, registry: ToolRegistry) -> None:
        registry.register(
            {
                "name": "github_create_issue",
                "description": "Create a new issue in a GitHub repository. Requires user approval.",
                "input_schema": {
                    "type": "object",
                    "properties": {
                        "owner": {"type": "string"},
                        "repo": {"type": "string"},
                        "title": {"type": "string"},
                        "body": {"type": "string"},
                        "labels": {"type": "array", "items": {"type": "string"}},
                    },
                    "required": ["owner", "repo", "title"],
                },
            },
            self.create_issue,
        )
        registry.register(
            {
                "name": "github_comment_on_issue",
                "description": "Post a comment on a GitHub issue. Requires user approval.",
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
            self.comment_on_issue,
        )
        registry.register(
            {
                "name": "github_update_issue",
                "description": (
                    "Update an existing GitHub issue's state, title, body, or labels. "
                    "Requires user approval."
                ),
                "input_schema": {
                    "type": "object",
                    "properties": {
                        "owner": {"type": "string"},
                        "repo": {"type": "string"},
                        "number": {"type": "integer", "minimum": 1},
                        "state": {"type": "string", "enum": ["open", "closed"]},
                        "title": {"type": "string"},
                        "body": {"type": "string"},
                        "labels": {"type": "array", "items": {"type": "string"}},
                    },
                    "required": ["owner", "repo", "number"],
                },
            },
            self.update_issue,
        )
