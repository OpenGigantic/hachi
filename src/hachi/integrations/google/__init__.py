"""Google Workspace integration hub.

The main entry point for the Google Workspace module.
It builds every service on one shared client, collects their scopes, and registers their tools.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

# Import specific services
from hachi.integrations.google.calendar import CalendarService
from hachi.integrations.google.client import GoogleHTTPClient
from hachi.integrations.google.contacts import ContactsService
from hachi.integrations.google.docs import DocsService
from hachi.integrations.google.drive import DriveService
from hachi.integrations.google.gmail import GmailService
from hachi.integrations.google.meet import MeetService
from hachi.integrations.google.planning import PlanningService
from hachi.integrations.google.sheets import SheetsService
from hachi.integrations.google.tasks import TasksService

if TYPE_CHECKING:
    from hachi.core.agent import ToolRegistry
    from hachi.core.security import ActionApprover
    from hachi.integrations.google.service import GoogleService


class GoogleIntegrationHub:
    """The orchestrator for all Google Workspace plugins.

    Instantiates services, aggregates required scopes, and mounts tools.
    """

    def __init__(self, approver: ActionApprover | None = None) -> None:
        """Build the services on one client and give the client every scope they need.

        Args:
            approver: The session approver that destructive tools ask before they act.
        """
        self.client = GoogleHTTPClient(scopes=[])
        # Wire the session approver so all destructive leaf tools can gate actions.
        self.client.approver = approver

        self._services: list[GoogleService] = [
            GmailService(client=self.client),
            CalendarService(client=self.client),
            DriveService(client=self.client),
            DocsService(client=self.client),
            SheetsService(client=self.client),
            ContactsService(client=self.client),
            MeetService(client=self.client),
            TasksService(client=self.client),
            PlanningService(client=self.client),
        ]

        # The client reads its scopes only when it fetches a token, so it can get them last.
        all_scopes: set[str] = set()
        for service in self._services:
            all_scopes.update(service.required_scopes)
        self.client.scopes = list(all_scopes)

    def register_tools(self, registry: ToolRegistry) -> None:
        """Loops through all active plugins and mounts their tools into the agent."""
        for service in self._services:
            service.register_tools(registry)
