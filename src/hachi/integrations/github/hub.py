"""GitHub integration hub: wire services and register read and gated write tools."""

from __future__ import annotations

from typing import TYPE_CHECKING

from hachi.integrations.github.actions import GitHubActions
from hachi.integrations.github.issues import GitHubIssues
from hachi.integrations.github.pull_requests import GitHubPullRequests
from hachi.integrations.github.repositories import GitHubRepositories

if TYPE_CHECKING:
    from hachi.core.agent import ToolRegistry
    from hachi.core.security import ActionApprover
    from hachi.integrations.github.service import GitHubService


class GitHubIntegrationHub:
    """Collect GitHub services and register their tools."""

    def __init__(self, approver: ActionApprover | None = None) -> None:
        # Each service reads the current token on demand so reconnects and
        # token rotations apply immediately without retaining stale secrets.
        self._services: list[GitHubService] = [
            GitHubRepositories(approver=approver),
            GitHubPullRequests(approver=approver),
            GitHubIssues(approver=approver),
            GitHubActions(approver=approver),
        ]

    def register_tools(self, registry: ToolRegistry) -> None:
        """Register all GitHub repository, pull-request, and issue tools."""
        for service in self._services:
            service.register_tools(registry)
