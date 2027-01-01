"""GitHub repository discovery, source browsing, search, and branch/file tools."""

from __future__ import annotations

import base64
import binascii
from typing import TYPE_CHECKING
from urllib.parse import quote

from hachi.integrations.github.service import GitHubService

if TYPE_CHECKING:
    from hachi.core.agent import ToolRegistry

_REPOSITORY_LIMIT = 100
_CONTENT_LIMIT = 200_000
_VISIBILITY_VALUES = frozenset({"public", "private", "all"})


def _slug(owner: str, repo: str) -> str:
    """Validate repository path components before inserting them into an API URL."""
    return GitHubService.repository_slug(owner, repo)


def _encode_path(path: str) -> str:
    """URL-encode each segment of a validated relative repository path."""
    return "/".join(quote(part, safe="") for part in path.split("/"))


class GitHubRepositories(GitHubService):
    """Browse repositories, files, commits, code search, and gated branch/file writes."""

    def list_repositories(self, limit: int = 30, visibility: str = "public") -> str:
        """List repositories for the authenticated account.

        Args:
            limit: Maximum number of repositories to return (1 to 100).
            visibility: Filter by ``"public"``, ``"private"``, or ``"all"``.
                Private repositories require a token with private repo access.
        """
        if visibility not in _VISIBILITY_VALUES:
            raise ValueError("visibility must be public, private, or all.")
        limit = max(1, min(int(limit), _REPOSITORY_LIMIT))
        payload = self._get(
            "/user/repos",
            {"visibility": visibility, "sort": "updated", "per_page": limit, "page": 1},
        )
        if not isinstance(payload, list):
            raise RuntimeError("GitHub returned an unexpected repository list.")
        if not payload:
            if visibility == "public":
                return (
                    "No public repositories were returned. Check your GitHub profile's "
                    "public repository visibility."
                )
            return f"No {visibility} repositories were returned for this GitHub account."
        rows = [
            f"- {item.get('full_name', 'unknown')} "
            f"({item.get('visibility', 'unknown')}; default branch: "
            f"{item.get('default_branch', 'unknown')})\n  "
            f"{item.get('html_url', '')}\n  {item.get('description') or 'No description'}"
            for item in payload
            if isinstance(item, dict)
        ]
        return "\n".join(rows) if rows else "No repositories were returned."

    def get_repository(self, owner: str, repo: str) -> str:
        """Get metadata for one repository."""
        payload = self._require_object(self._get(f"/repos/{_slug(owner, repo)}"))
        fields = (
            ("Name", "full_name"),
            ("Description", "description"),
            ("Visibility", "visibility"),
            ("Default branch", "default_branch"),
            ("Language", "language"),
            ("Stars", "stargazers_count"),
            ("Open issues", "open_issues_count"),
            ("Updated", "updated_at"),
            ("URL", "html_url"),
        )
        return "\n".join(
            f"{label}: {payload.get(key) if payload.get(key) is not None else '(not set)'}"
            for label, key in fields
        )

    def list_branches(self, owner: str, repo: str, limit: int = 30) -> str:
        """List branches in one repository."""
        limit = max(1, min(int(limit), _REPOSITORY_LIMIT))
        payload = self._get(
            f"/repos/{_slug(owner, repo)}/branches",
            {"per_page": limit, "page": 1},
        )
        if not isinstance(payload, list):
            raise RuntimeError("GitHub returned an unexpected branch list.")
        if not payload:
            return "No branches found."
        return "\n".join(
            f"- {item.get('name', 'unknown')} "
            f"(commit {item.get('commit', {}).get('sha', 'unknown')})"
            for item in payload
            if isinstance(item, dict)
        )

    def list_directory(self, owner: str, repo: str, path: str = "", ref: str = "") -> str:
        """List files and subdirectories at a repository path."""
        clean_path = self.validate_relative_path(path, allow_empty=True)
        endpoint = f"/repos/{_slug(owner, repo)}/contents"
        if clean_path:
            endpoint = f"{endpoint}/{_encode_path(clean_path)}"
        params = {"ref": ref} if ref else None
        payload = self._get(endpoint, params)
        if isinstance(payload, dict):
            kind = payload.get("type", "file")
            size = payload.get("size", 0)
            return f"{payload.get('path', clean_path)} ({kind}, {size} bytes)"
        if not payload:
            return "Directory is empty."
        lines = []
        for entry in payload:
            if not isinstance(entry, dict):
                continue
            kind = entry.get("type", "file")
            name = entry.get("path") or entry.get("name", "unknown")
            size = entry.get("size")
            suffix = f" ({size} bytes)" if kind == "file" and size is not None else ""
            lines.append(f"- [{kind}] {name}{suffix}")
        return "\n".join(lines) if lines else "Directory is empty."

    def read_file(self, owner: str, repo: str, path: str, ref: str = "") -> str:
        """Read a UTF-8 text file from a repository, capped at 200 KB."""
        clean_path = self.validate_relative_path(path)
        params = {"ref": ref} if ref else None
        payload = self._require_object(
            self._get(f"/repos/{_slug(owner, repo)}/contents/{_encode_path(clean_path)}", params)
        )
        if payload.get("type") != "file":
            raise ValueError("The requested repository path is not a file.")
        if payload.get("submodule_git_url") or payload.get("target"):
            raise ValueError("Submodules and symbolic links cannot be read as text files.")
        if int(payload.get("size", 0)) > _CONTENT_LIMIT:
            raise ValueError(f"File exceeds the {_CONTENT_LIMIT // 1000} KB read limit.")
        if payload.get("encoding") != "base64" or not isinstance(payload.get("content"), str):
            raise ValueError("GitHub did not return an encoded file. Try a smaller text file.")
        content = payload["content"]
        if len(content) > ((_CONTENT_LIMIT + 2) // 3) * 4 + 16:
            raise ValueError(f"File exceeds the {_CONTENT_LIMIT // 1000} KB read limit.")
        try:
            raw = base64.b64decode(content, validate=False)
            text = raw.decode("utf-8")
        except (ValueError, UnicodeDecodeError, binascii.Error) as exc:
            raise ValueError("The requested file is not valid UTF-8 text.") from exc
        if len(text.encode("utf-8")) > _CONTENT_LIMIT:
            raise ValueError(f"File exceeds the {_CONTENT_LIMIT // 1000} KB read limit.")
        blob_sha = payload.get("sha")
        sha_line = f"\nSHA: {blob_sha}" if isinstance(blob_sha, str) and blob_sha else ""
        return (
            f"File: {payload.get('path', clean_path)}\n"
            f"Ref: {ref or 'default branch'}{sha_line}\n\n{text}"
        )

    def list_commits(  # noqa: PLR0913 - tool schema parameters map directly to handler kwargs
        self,
        owner: str,
        repo: str,
        ref: str = "",
        path: str = "",
        limit: int = 20,
    ) -> str:
        """List recent commits in a repository, optionally filtered by branch or path."""
        limit = max(1, min(int(limit), _REPOSITORY_LIMIT))
        params: dict[str, object] = {"per_page": limit, "page": 1}
        if ref:
            params["sha"] = self.validate_ref(ref)
        if path:
            params["path"] = self.validate_relative_path(path)
        payload = self._get(f"/repos/{_slug(owner, repo)}/commits", params)
        if not isinstance(payload, list):
            raise RuntimeError("GitHub returned an unexpected commit list.")
        if not payload:
            return "No commits found."
        rows = []
        for item in payload:
            if not isinstance(item, dict):
                continue
            sha = str(item.get("sha", "unknown"))[:7]
            raw_commit = item.get("commit")
            commit = raw_commit if isinstance(raw_commit, dict) else {}
            raw_author = commit.get("author")
            author = raw_author if isinstance(raw_author, dict) else {}
            message = str(commit.get("message", "")).splitlines()
            headline = message[0] if message else "(no message)"
            rows.append(
                f"- {sha} {headline}\n"
                f"  Author: {author.get('name', 'unknown')} ({author.get('date', 'unknown')})"
            )
        return "\n".join(rows) if rows else "No commits found."

    def search_code(
        self,
        query: str,
        owner: str = "",
        repo: str = "",
        limit: int = 20,
    ) -> str:
        """Search code on GitHub, optionally scoped to one repository."""
        clean_query = query.strip()
        if not clean_query:
            raise ValueError("query must not be empty.")
        if bool(owner) != bool(repo):
            raise ValueError("Provide both owner and repo to scope search to a repository.")
        full_query = f"{clean_query} repo:{_slug(owner, repo)}" if owner and repo else clean_query
        limit = max(1, min(int(limit), _REPOSITORY_LIMIT))
        payload = self._require_object(
            self._get("/search/code", {"q": full_query, "per_page": limit, "page": 1})
        )
        items = payload.get("items")
        if not isinstance(items, list) or not items:
            return "No matching code results found."
        rows = []
        for item in items:
            if not isinstance(item, dict):
                continue
            raw_repo = item.get("repository")
            repo_info = raw_repo if isinstance(raw_repo, dict) else {}
            repo_name = repo_info.get("full_name", "unknown")
            rows.append(
                f"- {repo_name}: {item.get('path', 'unknown')}\n  {item.get('html_url', '')}"
            )
        return "\n".join(rows) if rows else "No matching code results found."

    def create_branch(self, owner: str, repo: str, branch: str, from_ref: str = "") -> str:
        """Create a new branch from a source ref or the repository default branch."""
        slug = _slug(owner, repo)
        clean_branch = self.validate_ref(branch, label="branch")
        base_ref = self.validate_ref(from_ref, label="from_ref") if from_ref else ""

        approved, reason = self.require_approval(
            action="github_create_branch",
            summary=f"Create branch '{clean_branch}' in {slug}",
            detail=f"Source ref: {base_ref or 'default branch'}",
        )
        if not approved:
            return f"Action not approved: {reason}"

        if not base_ref:
            repo_doc = self._require_object(self._get(f"/repos/{slug}"))
            default_branch = repo_doc.get("default_branch")
            if not isinstance(default_branch, str) or not default_branch:
                raise RuntimeError("Could not determine the repository default branch.")
            base_ref = default_branch

        encoded_ref = _encode_path(base_ref)
        commit_doc = self._require_object(self._get(f"/repos/{slug}/commits/{encoded_ref}"))
        sha = commit_doc.get("sha")
        if not isinstance(sha, str) or not sha:
            raise RuntimeError(f"Could not resolve commit SHA for ref '{base_ref}'.")

        created = self._post(
            f"/repos/{slug}/git/refs",
            {"ref": f"refs/heads/{clean_branch}", "sha": sha},
        )
        ref_name = created.get("ref", f"refs/heads/{clean_branch}")
        return f"Created branch {clean_branch} ({ref_name}) at {sha[:7]} in {slug}."

    def delete_branch(self, owner: str, repo: str, branch: str) -> str:
        """Delete a branch from a repository after user approval."""
        slug = _slug(owner, repo)
        clean_branch = self.validate_ref(branch, label="branch")

        approved, reason = self.require_approval(
            action="github_delete_branch",
            summary=f"Delete branch '{clean_branch}' in {slug}",
            detail=f"refs/heads/{clean_branch}",
        )
        if not approved:
            return f"Action not approved: {reason}"

        self._delete(f"/repos/{slug}/git/refs/heads/{_encode_path(clean_branch)}")
        return f"Deleted branch {clean_branch} in {slug}."

    def create_or_update_file(  # noqa: PLR0913 - tool schema parameters map directly to handler kwargs
        self,
        owner: str,
        repo: str,
        path: str,
        content: str,
        message: str,
        branch: str,
        sha: str = "",
    ) -> str:
        """Create or update a UTF-8 text file on a GitHub branch."""
        slug = _slug(owner, repo)
        clean_path = self.validate_relative_path(path)
        clean_branch = self.validate_ref(branch, label="branch")
        clean_message = message.strip()
        if not clean_message:
            raise ValueError("message must not be empty.")
        encoded_bytes = content.encode("utf-8")
        if len(encoded_bytes) > _CONTENT_LIMIT:
            raise ValueError(f"Content exceeds the {_CONTENT_LIMIT // 1000} KB write limit.")

        action_verb = "Update" if sha else "Create"
        approved, reason = self.require_approval(
            action="github_create_or_update_file",
            summary=f"{action_verb} '{clean_path}' on branch '{clean_branch}' in {slug}",
            detail=clean_message,
        )
        if not approved:
            return f"Action not approved: {reason}"

        body: dict[str, object] = {
            "message": clean_message,
            "content": base64.b64encode(encoded_bytes).decode("ascii"),
            "branch": clean_branch,
        }
        if sha:
            body["sha"] = sha

        payload = self._put(f"/repos/{slug}/contents/{_encode_path(clean_path)}", body)
        raw_commit = payload.get("commit")
        commit = raw_commit if isinstance(raw_commit, dict) else {}
        commit_sha = str(commit.get("sha", "unknown"))[:7]
        html_url = commit.get("html_url", "")
        return f"Committed {clean_path} to {slug}@{clean_branch} ({commit_sha})." + (
            f"\n{html_url}" if html_url else ""
        )

    def register_tools(self, registry: ToolRegistry) -> None:
        """Register repository read and gated write tools."""
        self._register_read_tools(registry)
        self._register_write_tools(registry)

    def _register_read_tools(self, registry: ToolRegistry) -> None:
        registry.register(
            {
                "name": "github_list_repositories",
                "description": (
                    "List repositories for the connected GitHub account. Use visibility='all' "
                    "or 'private' when authenticated with private repository access."
                ),
                "input_schema": {
                    "type": "object",
                    "properties": {
                        "limit": {"type": "integer", "minimum": 1, "maximum": _REPOSITORY_LIMIT},
                        "visibility": {"type": "string", "enum": ["public", "private", "all"]},
                    },
                    "required": [],
                },
            },
            self.list_repositories,
        )
        registry.register(
            {
                "name": "github_get_repository",
                "description": "Read metadata for a GitHub repository.",
                "input_schema": {
                    "type": "object",
                    "properties": {"owner": {"type": "string"}, "repo": {"type": "string"}},
                    "required": ["owner", "repo"],
                },
            },
            self.get_repository,
        )
        registry.register(
            {
                "name": "github_list_branches",
                "description": "List branches in a GitHub repository.",
                "input_schema": {
                    "type": "object",
                    "properties": {
                        "owner": {"type": "string"},
                        "repo": {"type": "string"},
                        "limit": {"type": "integer", "minimum": 1, "maximum": _REPOSITORY_LIMIT},
                    },
                    "required": ["owner", "repo"],
                },
            },
            self.list_branches,
        )
        registry.register(
            {
                "name": "github_list_directory",
                "description": "List files and directories inside a GitHub repository path.",
                "input_schema": {
                    "type": "object",
                    "properties": {
                        "owner": {"type": "string"},
                        "repo": {"type": "string"},
                        "path": {"type": "string"},
                        "ref": {"type": "string"},
                    },
                    "required": ["owner", "repo"],
                },
            },
            self.list_directory,
        )
        registry.register(
            {
                "name": "github_read_file",
                "description": (
                    "Read a UTF-8 text file from a GitHub repository, optionally at a branch "
                    "or commit ref. File output is limited to 200 KB."
                ),
                "input_schema": {
                    "type": "object",
                    "properties": {
                        "owner": {"type": "string"},
                        "repo": {"type": "string"},
                        "path": {"type": "string"},
                        "ref": {"type": "string"},
                    },
                    "required": ["owner", "repo", "path"],
                },
            },
            self.read_file,
        )
        registry.register(
            {
                "name": "github_list_commits",
                "description": "List recent commits in a GitHub repository.",
                "input_schema": {
                    "type": "object",
                    "properties": {
                        "owner": {"type": "string"},
                        "repo": {"type": "string"},
                        "ref": {"type": "string"},
                        "path": {"type": "string"},
                        "limit": {"type": "integer", "minimum": 1, "maximum": _REPOSITORY_LIMIT},
                    },
                    "required": ["owner", "repo"],
                },
            },
            self.list_commits,
        )
        registry.register(
            {
                "name": "github_search_code",
                "description": (
                    "Search code on GitHub, optionally scoped to a specific owner and repo."
                ),
                "input_schema": {
                    "type": "object",
                    "properties": {
                        "query": {"type": "string"},
                        "owner": {"type": "string"},
                        "repo": {"type": "string"},
                        "limit": {"type": "integer", "minimum": 1, "maximum": _REPOSITORY_LIMIT},
                    },
                    "required": ["query"],
                },
            },
            self.search_code,
        )

    def _register_write_tools(self, registry: ToolRegistry) -> None:
        registry.register(
            {
                "name": "github_create_branch",
                "description": (
                    "Create a new branch in a GitHub repository from a source ref or the "
                    "default branch. Requires user approval."
                ),
                "input_schema": {
                    "type": "object",
                    "properties": {
                        "owner": {"type": "string"},
                        "repo": {"type": "string"},
                        "branch": {"type": "string"},
                        "from_ref": {"type": "string"},
                    },
                    "required": ["owner", "repo", "branch"],
                },
            },
            self.create_branch,
        )
        registry.register(
            {
                "name": "github_delete_branch",
                "description": (
                    "Delete a branch in a GitHub repository (for example, after a pull request "
                    "is merged). Requires user approval."
                ),
                "input_schema": {
                    "type": "object",
                    "properties": {
                        "owner": {"type": "string"},
                        "repo": {"type": "string"},
                        "branch": {"type": "string"},
                    },
                    "required": ["owner", "repo", "branch"],
                },
            },
            self.delete_branch,
        )
        registry.register(
            {
                "name": "github_create_or_update_file",
                "description": (
                    "Create or update a UTF-8 text file on a GitHub branch with a commit message. "
                    "Pass sha when updating an existing file. Requires user approval."
                ),
                "input_schema": {
                    "type": "object",
                    "properties": {
                        "owner": {"type": "string"},
                        "repo": {"type": "string"},
                        "path": {"type": "string"},
                        "content": {"type": "string"},
                        "message": {"type": "string"},
                        "branch": {"type": "string"},
                        "sha": {"type": "string"},
                    },
                    "required": ["owner", "repo", "path", "content", "message", "branch"],
                },
            },
            self.create_or_update_file,
        )
