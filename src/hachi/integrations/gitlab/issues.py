"""GitLab issue inspection and approval-gated write tools."""

from __future__ import annotations

from typing import TYPE_CHECKING

from hachi.integrations.gitlab.service import GitLabService

if TYPE_CHECKING:
    from hachi.core.agent import ToolRegistry

_LIST_LIMIT = 100


class GitLabIssues(GitLabService):
    """Read, create, and comment on issues in a GitLab project."""

    def list_issues(
        self,
        project: str,
        state: str = "opened",
        labels: str = "",
        limit: int = 20,
    ) -> str:
        """List issues in a GitLab project."""
        if state not in {"opened", "closed", "all"}:
            raise ValueError("state must be opened, closed, or all.")
        limit = max(1, min(int(limit), _LIST_LIMIT))
        params: dict[str, object] = {"state": state, "per_page": limit, "page": 1}
        if labels.strip():
            params["labels"] = labels.strip()

        payload = self._get(f"/projects/{self.project_id(project)}/issues", params)
        if not isinstance(payload, list):
            raise RuntimeError("GitLab returned an unexpected issue list.")
        if not payload:
            return "No issues found."
        rows = []
        for item in payload:
            if not isinstance(item, dict):
                continue
            item_labels = item.get("labels")
            label_text = (
                ", ".join(str(lbl) for lbl in item_labels)
                if isinstance(item_labels, list) and item_labels
                else "(none)"
            )
            rows.append(
                f"#{item.get('iid')} {item.get('title', 'Untitled')} [{item.get('state')}]\n"
                f"Author: {item.get('author', {}).get('username', 'unknown')} | "
                f"Labels: {label_text}\n"
                f"{item.get('web_url', '')}"
            )
        return "\n\n".join(rows) if rows else "No issues found."

    def get_issue(self, project: str, iid: int) -> str:
        """Read one GitLab issue's metadata and description."""
        if iid < 1:
            raise ValueError("iid must be a positive issue number.")
        payload = self._require_object(
            self._get(f"/projects/{self.project_id(project)}/issues/{iid}")
        )
        raw_labels = payload.get("labels")
        labels_text = (
            ", ".join(str(lbl) for lbl in raw_labels)
            if isinstance(raw_labels, list) and raw_labels
            else "(none)"
        )
        return (
            f"#{payload.get('iid')} {payload.get('title', 'Untitled')}\n"
            f"State: {payload.get('state')}\n"
            f"Author: {payload.get('author', {}).get('username', 'unknown')}\n"
            f"Labels: {labels_text}\n"
            f"URL: {payload.get('web_url', '')}\n\n"
            f"{payload.get('description') or 'No description.'}"
        )

    def create_issue(
        self,
        project: str,
        title: str,
        description: str = "",
        labels: list[str] | None = None,
    ) -> str:
        """Create a new issue in a GitLab project after user approval."""
        clean_title = title.strip()
        if not clean_title:
            raise ValueError("title must not be empty.")
        encoded_project = self.project_id(project)

        approved, reason = self.require_approval(
            action="gitlab_create_issue",
            summary=f"Create GitLab issue '{clean_title}' in {project}",
            detail=description[:400],
        )
        if not approved:
            return f"Action not approved: {reason}"

        payload: dict[str, object] = {"title": clean_title, "description": description}
        if labels:
            clean_labels = [str(label).strip() for label in labels if str(label).strip()]
            if clean_labels:
                payload["labels"] = ",".join(clean_labels)
        created = self._post(f"/projects/{encoded_project}/issues", payload)
        return (
            f"Created issue #{created.get('iid')} {created.get('title', clean_title)}\n"
            f"{created.get('web_url', '')}"
        )

    def comment_on_issue(self, project: str, iid: int, body: str) -> str:
        """Post a comment on a GitLab issue after user approval."""
        if iid < 1:
            raise ValueError("iid must be a positive issue number.")
        clean_body = body.strip()
        if not clean_body:
            raise ValueError("body must not be empty.")
        encoded_project = self.project_id(project)

        approved, reason = self.require_approval(
            action="gitlab_comment_on_issue",
            summary=f"Comment on GitLab issue #{iid} in {project}",
            detail=clean_body[:400],
        )
        if not approved:
            return f"Action not approved: {reason}"

        self._post(f"/projects/{encoded_project}/issues/{iid}/notes", {"body": clean_body})
        return f"Posted comment on issue #{iid} in {project}."

    def register_tools(self, registry: ToolRegistry) -> None:
        """Register issue read and gated write tools."""
        registry.register(
            {
                "name": "gitlab_list_issues",
                "description": "List issues in a GitLab project.",
                "input_schema": {
                    "type": "object",
                    "properties": {
                        "project": {"type": "string"},
                        "state": {"type": "string", "enum": ["opened", "closed", "all"]},
                        "labels": {"type": "string"},
                        "limit": {"type": "integer", "minimum": 1, "maximum": _LIST_LIMIT},
                    },
                    "required": ["project"],
                },
            },
            self.list_issues,
        )
        registry.register(
            {
                "name": "gitlab_get_issue",
                "description": "Read a GitLab issue's metadata and description.",
                "input_schema": {
                    "type": "object",
                    "properties": {
                        "project": {"type": "string"},
                        "iid": {"type": "integer", "minimum": 1},
                    },
                    "required": ["project", "iid"],
                },
            },
            self.get_issue,
        )
        registry.register(
            {
                "name": "gitlab_create_issue",
                "description": "Create a new issue in a GitLab project. Requires user approval.",
                "input_schema": {
                    "type": "object",
                    "properties": {
                        "project": {"type": "string"},
                        "title": {"type": "string"},
                        "description": {"type": "string"},
                        "labels": {"type": "array", "items": {"type": "string"}},
                    },
                    "required": ["project", "title"],
                },
            },
            self.create_issue,
        )
        registry.register(
            {
                "name": "gitlab_comment_on_issue",
                "description": "Post a comment on a GitLab issue. Requires user approval.",
                "input_schema": {
                    "type": "object",
                    "properties": {
                        "project": {"type": "string"},
                        "iid": {"type": "integer", "minimum": 1},
                        "body": {"type": "string"},
                    },
                    "required": ["project", "iid", "body"],
                },
            },
            self.comment_on_issue,
        )
