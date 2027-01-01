"""GitHub Actions workflow run inspection tools."""

from __future__ import annotations

from typing import TYPE_CHECKING

from hachi.integrations.github.service import GitHubService

if TYPE_CHECKING:
    from hachi.core.agent import ToolRegistry

_LIST_LIMIT = 100
_RUN_STATUSES = frozenset(
    {
        "completed",
        "action_required",
        "cancelled",
        "failure",
        "neutral",
        "skipped",
        "stale",
        "success",
        "timed_out",
        "in_progress",
        "queued",
        "requested",
        "waiting",
        "pending",
    }
)


class GitHubActions(GitHubService):
    """Inspect GitHub Actions workflow runs for a repository."""

    def list_workflow_runs(
        self,
        owner: str,
        repo: str,
        branch: str = "",
        status: str = "",
        limit: int = 20,
    ) -> str:
        """List recent GitHub Actions workflow runs in a repository."""
        slug = self.repository_slug(owner, repo)
        limit = max(1, min(int(limit), _LIST_LIMIT))
        params: dict[str, object] = {"per_page": limit, "page": 1}
        if branch:
            params["branch"] = self.validate_ref(branch, label="branch")
        if status:
            clean_status = status.strip().lower()
            if clean_status not in _RUN_STATUSES:
                raise ValueError(f"Unsupported workflow run status: {status!r}.")
            params["status"] = clean_status

        payload = self._require_object(self._get(f"/repos/{slug}/actions/runs", params))
        runs = payload.get("workflow_runs")
        if not isinstance(runs, list) or not runs:
            return "No workflow runs found."

        lines: list[str] = []
        for run in runs:
            if not isinstance(run, dict):
                continue
            run_status = str(run.get("status") or "unknown")
            conclusion = run.get("conclusion")
            state = f"{run_status}/{conclusion}" if conclusion else run_status
            name = run.get("name") or "Workflow"
            title = run.get("display_title") or ""
            head_branch = run.get("head_branch") or "unknown"
            updated_at = run.get("updated_at") or "unknown"
            url = run.get("html_url") or ""
            header = f"- #{run.get('id', 'unknown')} {name} [{state}] on {head_branch}"
            if title and title != name:
                header = f"{header}: {title}"
            lines.append(f"{header}\n  Updated: {updated_at}" + (f"\n  {url}" if url else ""))
        return "\n".join(lines) if lines else "No workflow runs found."

    def register_tools(self, registry: ToolRegistry) -> None:
        """Register GitHub Actions read tools."""
        registry.register(
            {
                "name": "github_list_workflow_runs",
                "description": (
                    "List recent GitHub Actions workflow runs for a repository, optionally "
                    "filtered by branch or status."
                ),
                "input_schema": {
                    "type": "object",
                    "properties": {
                        "owner": {"type": "string"},
                        "repo": {"type": "string"},
                        "branch": {"type": "string"},
                        "status": {"type": "string"},
                        "limit": {"type": "integer", "minimum": 1, "maximum": _LIST_LIMIT},
                    },
                    "required": ["owner", "repo"],
                },
            },
            self.list_workflow_runs,
        )
