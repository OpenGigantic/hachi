"""GitLab project, branch, and repository-file tools."""

from __future__ import annotations

import base64
import binascii
from typing import TYPE_CHECKING
from urllib.parse import quote

from hachi.integrations.gitlab.service import GitLabService

if TYPE_CHECKING:
    from hachi.core.agent import ToolRegistry

_PROJECT_LIMIT = 100
_CONTENT_LIMIT = 200_000
_PIPELINE_STATUSES = frozenset(
    {
        "created",
        "waiting_for_resource",
        "preparing",
        "pending",
        "running",
        "success",
        "failed",
        "canceled",
        "skipped",
        "manual",
        "scheduled",
    }
)


class GitLabProjects(GitLabService):
    """Read projects and repository source files."""

    def list_projects(self, limit: int = 30) -> str:
        """List projects the authenticated user is a member of."""
        limit = max(1, min(int(limit), _PROJECT_LIMIT))
        payload = self._get(
            "/projects",
            {"membership": "true", "order_by": "last_activity_at", "per_page": limit, "page": 1},
        )
        if not isinstance(payload, list):
            raise RuntimeError("GitLab returned an unexpected project list.")
        if not payload:
            return "No projects were returned for this GitLab account."
        return "\n".join(
            f"- {project.get('path_with_namespace', 'unknown')} "
            f"({project.get('visibility', 'unknown')}; default branch: "
            f"{project.get('default_branch') or 'unknown'})\n  "
            f"{project.get('web_url', '')}\n  {project.get('description') or 'No description'}"
            for project in payload
            if isinstance(project, dict)
        )

    def get_project(self, project: str) -> str:
        """Get metadata for a GitLab project by ID or full path."""
        payload = self._get(f"/projects/{self.project_id(project)}")
        if not isinstance(payload, dict):
            raise RuntimeError("GitLab returned an unexpected project document.")
        fields = (
            ("Name", "path_with_namespace"),
            ("Description", "description"),
            ("Visibility", "visibility"),
            ("Default branch", "default_branch"),
            ("URL", "web_url"),
            ("Last activity", "last_activity_at"),
        )
        return "\n".join(
            f"{label}: {payload.get(key) if payload.get(key) is not None else '(not set)'}"
            for label, key in fields
        )

    def list_branches(self, project: str, limit: int = 30) -> str:
        """List branches in a GitLab project."""
        limit = max(1, min(int(limit), _PROJECT_LIMIT))
        payload = self._get(
            f"/projects/{self.project_id(project)}/repository/branches",
            {"per_page": limit, "page": 1},
        )
        if not isinstance(payload, list):
            raise RuntimeError("GitLab returned an unexpected branch list.")
        if not payload:
            return "No branches found."
        return "\n".join(
            f"- {branch.get('name', 'unknown')} "
            f"(commit {branch.get('commit', {}).get('id', 'unknown')})"
            for branch in payload
            if isinstance(branch, dict)
        )

    def read_file(self, project: str, file_path: str, ref: str = "") -> str:
        """Read a UTF-8 text file from a GitLab project, capped at 200 KB."""
        if (
            not file_path
            or file_path.startswith("/")
            or "\\" in file_path
            or any(ord(char) < 32 for char in file_path)
            or any(part in {".", ".."} for part in file_path.split("/"))
        ):
            raise ValueError("file_path must be a safe relative repository path.")

        project_id = self.project_id(project)
        encoded_path = quote(file_path, safe="")
        params = {"ref": ref} if ref else None
        payload = self._get(
            f"/projects/{project_id}/repository/files/{encoded_path}",
            params,
        )
        if not isinstance(payload, dict):
            raise RuntimeError("GitLab returned an unexpected file document.")
        if int(payload.get("size", 0)) > _CONTENT_LIMIT:
            raise ValueError(f"File exceeds the {_CONTENT_LIMIT // 1000} KB read limit.")
        content = payload.get("content")
        if payload.get("encoding") != "base64" or not isinstance(content, str):
            raise ValueError("GitLab did not return a base64-encoded repository file.")
        if len(content) > ((_CONTENT_LIMIT + 2) // 3) * 4 + 16:
            raise ValueError(f"File exceeds the {_CONTENT_LIMIT // 1000} KB read limit.")
        try:
            text = base64.b64decode(content, validate=False).decode("utf-8")
        except (ValueError, UnicodeDecodeError, binascii.Error) as exc:
            raise ValueError("The requested GitLab file is not valid UTF-8 text.") from exc
        if len(text.encode("utf-8")) > _CONTENT_LIMIT:
            raise ValueError(f"File exceeds the {_CONTENT_LIMIT // 1000} KB read limit.")
        return f"File: {file_path}\nRef: {ref or 'default branch'}\n\n{text}"

    def list_pipelines(
        self,
        project: str,
        ref: str = "",
        status: str = "",
        limit: int = 20,
    ) -> str:
        """List recent CI/CD pipelines for a GitLab project."""
        limit = max(1, min(int(limit), _PROJECT_LIMIT))
        params: dict[str, object] = {"per_page": limit, "page": 1}
        if ref:
            params["ref"] = self.validate_ref(ref, label="ref")
        if status:
            clean_status = status.strip().lower()
            if clean_status not in _PIPELINE_STATUSES:
                raise ValueError(f"Unsupported GitLab pipeline status: {status!r}.")
            params["status"] = clean_status

        payload = self._get(f"/projects/{self.project_id(project)}/pipelines", params)
        if not isinstance(payload, list):
            raise RuntimeError("GitLab returned an unexpected pipeline list.")
        if not payload:
            return "No pipelines found."
        lines = []
        for item in payload:
            if not isinstance(item, dict):
                continue
            sha = str(item.get("sha", "unknown"))[:7]
            lines.append(
                f"- #{item.get('id', 'unknown')} [{item.get('status', 'unknown')}] "
                f"ref={item.get('ref', 'unknown')} ({sha})\n  "
                f"Updated: {item.get('updated_at', 'unknown')}\n  {item.get('web_url', '')}"
            )
        return "\n".join(lines) if lines else "No pipelines found."

    def register_tools(self, registry: ToolRegistry) -> None:
        registry.register(
            {
                "name": "gitlab_list_projects",
                "description": "List GitLab projects where the connected account is a member.",
                "input_schema": {
                    "type": "object",
                    "properties": {
                        "limit": {"type": "integer", "minimum": 1, "maximum": _PROJECT_LIMIT}
                    },
                    "required": [],
                },
            },
            self.list_projects,
        )
        registry.register(
            {
                "name": "gitlab_get_project",
                "description": (
                    "Read metadata for a GitLab project using its numeric ID or full path."
                ),
                "input_schema": {
                    "type": "object",
                    "properties": {"project": {"type": "string"}},
                    "required": ["project"],
                },
            },
            self.get_project,
        )
        registry.register(
            {
                "name": "gitlab_list_branches",
                "description": "List branches in a GitLab project.",
                "input_schema": {
                    "type": "object",
                    "properties": {
                        "project": {"type": "string"},
                        "limit": {"type": "integer", "minimum": 1, "maximum": _PROJECT_LIMIT},
                    },
                    "required": ["project"],
                },
            },
            self.list_branches,
        )
        registry.register(
            {
                "name": "gitlab_read_file",
                "description": (
                    "Read a UTF-8 file from a GitLab project at an optional branch or commit ref; "
                    "capped at 200 KB."
                ),
                "input_schema": {
                    "type": "object",
                    "properties": {
                        "project": {"type": "string"},
                        "file_path": {"type": "string"},
                        "ref": {"type": "string"},
                    },
                    "required": ["project", "file_path"],
                },
            },
            self.read_file,
        )
        registry.register(
            {
                "name": "gitlab_list_pipelines",
                "description": (
                    "List recent CI/CD pipelines in a GitLab project, optionally filtered by "
                    "branch ref or status."
                ),
                "input_schema": {
                    "type": "object",
                    "properties": {
                        "project": {"type": "string"},
                        "ref": {"type": "string"},
                        "status": {"type": "string"},
                        "limit": {"type": "integer", "minimum": 1, "maximum": _PROJECT_LIMIT},
                    },
                    "required": ["project"],
                },
            },
            self.list_pipelines,
        )
