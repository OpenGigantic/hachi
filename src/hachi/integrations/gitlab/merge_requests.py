"""GitLab merge-request inspection and approval-gated write tools."""

from __future__ import annotations

from typing import TYPE_CHECKING

from hachi.integrations.gitlab.service import GitLabService

if TYPE_CHECKING:
    from hachi.core.agent import ToolRegistry

_MR_LIMIT = 100
_DIFF_PREVIEW_CHARS = 2_000


class GitLabMergeRequests(GitLabService):
    """Read, comment on, create, and merge GitLab merge requests."""

    def list_merge_requests(self, project: str, state: str = "opened", limit: int = 20) -> str:
        """List merge requests for a project."""
        if state not in {"opened", "closed", "merged", "locked", "all"}:
            raise ValueError("state must be opened, closed, merged, locked, or all.")
        limit = max(1, min(int(limit), _MR_LIMIT))
        params = {"state": state, "per_page": limit, "page": 1}
        payload = self._get(
            f"/projects/{self.project_id(project)}/merge_requests",
            params,
        )
        if not isinstance(payload, list):
            raise RuntimeError("GitLab returned an unexpected merge-request list.")
        if not payload:
            return "No merge requests found."
        return "\n\n".join(
            f"!{mr.get('iid')} {mr.get('title', 'Untitled')} [{mr.get('state')}]\n"
            f"Author: {mr.get('author', {}).get('username', 'unknown')}\n"
            f"Source: {mr.get('source_branch', 'unknown')} -> "
            f"Target: {mr.get('target_branch', 'unknown')}\n"
            f"{mr.get('web_url', '')}"
            for mr in payload
            if isinstance(mr, dict)
        )

    def get_merge_request(self, project: str, iid: int) -> str:
        """Get one merge request's metadata and description."""
        if iid < 1:
            raise ValueError("iid must be a positive merge-request number.")
        payload = self._require_object(
            self._get(f"/projects/{self.project_id(project)}/merge_requests/{iid}")
        )
        return (
            f"!{payload.get('iid')} {payload.get('title', 'Untitled')}\n"
            f"State: {payload.get('state')}\n"
            f"Author: {payload.get('author', {}).get('username', 'unknown')}\n"
            f"Draft: {payload.get('draft', False)}\n"
            f"Source: {payload.get('source_branch', 'unknown')}\n"
            f"Target: {payload.get('target_branch', 'unknown')}\n"
            f"URL: {payload.get('web_url', '')}\n\n"
            f"{payload.get('description') or 'No description.'}"
        )

    def list_merge_request_changes(self, project: str, iid: int, limit: int = 30) -> str:
        """List changed files and truncated diffs for a merge request."""
        if iid < 1:
            raise ValueError("iid must be a positive merge-request number.")
        limit = max(1, min(int(limit), _MR_LIMIT))
        payload = self._require_object(
            self._get(f"/projects/{self.project_id(project)}/merge_requests/{iid}/changes")
        )
        changes = payload.get("changes")
        if not isinstance(changes, list) or not changes:
            return "No changed files found."
        blocks = []
        for change in changes[:limit]:
            if not isinstance(change, dict):
                continue
            path = change.get("new_path") or change.get("old_path") or "unknown"
            status = (
                "added"
                if change.get("new_file")
                else "deleted"
                if change.get("deleted_file")
                else "renamed"
                if change.get("renamed_file")
                else "modified"
            )
            diff = change.get("diff")
            header = f"- {path} [{status}]"
            if isinstance(diff, str) and diff:
                snippet = diff[:_DIFF_PREVIEW_CHARS]
                if len(diff) > _DIFF_PREVIEW_CHARS:
                    snippet += "\n... (diff truncated)"
                blocks.append(f"{header}\n{snippet}")
            else:
                blocks.append(header)
        return "\n\n".join(blocks) if blocks else "No changed files found."

    def list_merge_request_notes(self, project: str, iid: int, limit: int = 30) -> str:
        """List comments (notes) on a merge request."""
        if iid < 1:
            raise ValueError("iid must be a positive merge-request number.")
        limit = max(1, min(int(limit), _MR_LIMIT))
        payload = self._get(
            f"/projects/{self.project_id(project)}/merge_requests/{iid}/notes",
            {"per_page": limit, "page": 1},
        )
        if not isinstance(payload, list):
            raise RuntimeError("GitLab returned an unexpected merge-request note list.")
        if not payload:
            return "No comments found."
        return "\n\n".join(
            f"{item.get('author', {}).get('username', 'unknown')} "
            f"({item.get('created_at', 'unknown')}):\n"
            f"{item.get('body') or '(empty comment)'}"
            for item in payload
            if isinstance(item, dict)
        )

    def create_merge_request(  # noqa: PLR0913 - tool schema parameters map directly to handler kwargs
        self,
        project: str,
        title: str,
        source_branch: str,
        target_branch: str,
        description: str = "",
    ) -> str:
        """Create a new merge request in a GitLab project after user approval."""
        clean_title = title.strip()
        if not clean_title:
            raise ValueError("title must not be empty.")
        clean_source = self.validate_ref(source_branch, label="source_branch")
        clean_target = self.validate_ref(target_branch, label="target_branch")
        encoded_project = self.project_id(project)

        approved, reason = self.require_approval(
            action="gitlab_create_merge_request",
            summary=(
                f"Create merge request '{clean_title}' in {project} "
                f"({clean_source} -> {clean_target})"
            ),
            detail=description[:400],
        )
        if not approved:
            return f"Action not approved: {reason}"

        created = self._post(
            f"/projects/{encoded_project}/merge_requests",
            {
                "title": clean_title,
                "source_branch": clean_source,
                "target_branch": clean_target,
                "description": description,
            },
        )
        return (
            f"Created merge request !{created.get('iid')} {created.get('title', clean_title)}\n"
            f"{created.get('web_url', '')}"
        )

    def comment_on_merge_request(self, project: str, iid: int, body: str) -> str:
        """Post a comment (note) on a GitLab merge request after user approval."""
        if iid < 1:
            raise ValueError("iid must be a positive merge-request number.")
        clean_body = body.strip()
        if not clean_body:
            raise ValueError("body must not be empty.")
        encoded_project = self.project_id(project)

        approved, reason = self.require_approval(
            action="gitlab_comment_on_merge_request",
            summary=f"Comment on merge request !{iid} in {project}",
            detail=clean_body[:400],
        )
        if not approved:
            return f"Action not approved: {reason}"

        self._post(
            f"/projects/{encoded_project}/merge_requests/{iid}/notes",
            {"body": clean_body},
        )
        return f"Posted comment on MR !{iid} in {project}."

    def merge_merge_request(
        self,
        project: str,
        iid: int,
        *,
        squash: bool = False,
        should_remove_source_branch: bool = False,
    ) -> str:
        """Merge a GitLab merge request after user approval."""
        if iid < 1:
            raise ValueError("iid must be a positive merge-request number.")
        encoded_project = self.project_id(project)

        approved, reason = self.require_approval(
            action="gitlab_merge_merge_request",
            summary=f"Merge MR !{iid} in {project}",
            detail=f"squash={squash}, remove_source_branch={should_remove_source_branch}",
        )
        if not approved:
            return f"Action not approved: {reason}"

        merged = self._put(
            f"/projects/{encoded_project}/merge_requests/{iid}/merge",
            {
                "squash": squash,
                "should_remove_source_branch": should_remove_source_branch,
            },
        )
        state = merged.get("state") or "merged"
        url = merged.get("web_url") or ""
        return f"Merged MR !{iid} in {project} ({state})." + (f"\n{url}" if url else "")

    def register_tools(self, registry: ToolRegistry) -> None:
        """Register merge-request read and gated write tools."""
        self._register_read_tools(registry)
        self._register_write_tools(registry)

    def _register_read_tools(self, registry: ToolRegistry) -> None:
        registry.register(
            {
                "name": "gitlab_list_merge_requests",
                "description": "List merge requests in a GitLab project.",
                "input_schema": {
                    "type": "object",
                    "properties": {
                        "project": {"type": "string"},
                        "state": {
                            "type": "string",
                            "enum": ["opened", "closed", "merged", "locked", "all"],
                        },
                        "limit": {"type": "integer", "minimum": 1, "maximum": _MR_LIMIT},
                    },
                    "required": ["project"],
                },
            },
            self.list_merge_requests,
        )
        registry.register(
            {
                "name": "gitlab_get_merge_request",
                "description": "Read a GitLab merge request's metadata and description.",
                "input_schema": {
                    "type": "object",
                    "properties": {
                        "project": {"type": "string"},
                        "iid": {"type": "integer", "minimum": 1},
                    },
                    "required": ["project", "iid"],
                },
            },
            self.get_merge_request,
        )
        registry.register(
            {
                "name": "gitlab_list_merge_request_changes",
                "description": "List changed files and diff previews for a GitLab merge request.",
                "input_schema": {
                    "type": "object",
                    "properties": {
                        "project": {"type": "string"},
                        "iid": {"type": "integer", "minimum": 1},
                        "limit": {"type": "integer", "minimum": 1, "maximum": _MR_LIMIT},
                    },
                    "required": ["project", "iid"],
                },
            },
            self.list_merge_request_changes,
        )
        registry.register(
            {
                "name": "gitlab_list_merge_request_notes",
                "description": "List comments (notes) on a GitLab merge request.",
                "input_schema": {
                    "type": "object",
                    "properties": {
                        "project": {"type": "string"},
                        "iid": {"type": "integer", "minimum": 1},
                        "limit": {"type": "integer", "minimum": 1, "maximum": _MR_LIMIT},
                    },
                    "required": ["project", "iid"],
                },
            },
            self.list_merge_request_notes,
        )

    def _register_write_tools(self, registry: ToolRegistry) -> None:
        registry.register(
            {
                "name": "gitlab_create_merge_request",
                "description": (
                    "Create a new merge request in a GitLab project. Requires user approval."
                ),
                "input_schema": {
                    "type": "object",
                    "properties": {
                        "project": {"type": "string"},
                        "title": {"type": "string"},
                        "source_branch": {"type": "string"},
                        "target_branch": {"type": "string"},
                        "description": {"type": "string"},
                    },
                    "required": ["project", "title", "source_branch", "target_branch"],
                },
            },
            self.create_merge_request,
        )
        registry.register(
            {
                "name": "gitlab_comment_on_merge_request",
                "description": (
                    "Post a comment on a GitLab merge request. Requires user approval."
                ),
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
            self.comment_on_merge_request,
        )
        registry.register(
            {
                "name": "gitlab_merge_merge_request",
                "description": "Merge a GitLab merge request. Requires user approval.",
                "input_schema": {
                    "type": "object",
                    "properties": {
                        "project": {"type": "string"},
                        "iid": {"type": "integer", "minimum": 1},
                        "squash": {"type": "boolean"},
                        "should_remove_source_branch": {"type": "boolean"},
                    },
                    "required": ["project", "iid"],
                },
            },
            self.merge_merge_request,
        )
