"""GitLab integration hub."""

from __future__ import annotations

from typing import TYPE_CHECKING

from hachi.integrations.gitlab.issues import GitLabIssues
from hachi.integrations.gitlab.merge_requests import GitLabMergeRequests
from hachi.integrations.gitlab.projects import GitLabProjects

if TYPE_CHECKING:
    from hachi.core.agent import ToolRegistry
    from hachi.core.security import ActionApprover
    from hachi.integrations.gitlab.service import GitLabService


class GitLabIntegrationHub:
    """Register GitLab project, pipeline, merge-request, and issue tools."""

    def __init__(
        self,
        approver: ActionApprover | None = None,
        base_url: str | None = None,
    ) -> None:
        self._services: list[GitLabService] = [
            GitLabProjects(approver=approver, base_url=base_url),
            GitLabMergeRequests(approver=approver, base_url=base_url),
            GitLabIssues(approver=approver, base_url=base_url),
        ]

    def register_tools(self, registry: ToolRegistry) -> None:
        """Register all GitLab read and approval-gated write tools."""
        for service in self._services:
            service.register_tools(registry)
