"""The native integrations that give the agent tools, one registration line each.

Adding an integration means adding its folder under ``hachi/integrations`` and one
line to ``NATIVE_INTEGRATIONS``; the gateway builds its capability table from it.
Each entry's ``services`` factory imports its integration only when called, so an
integration's dependencies load only once it is enabled and configured.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from hachi.core.security import ActionApprover
    from hachi.integrations.service import IntegrationService

ServicesFactory = Callable[["ActionApprover | None"], "tuple[IntegrationService, ...]"]


@dataclass(frozen=True, slots=True)
class NativeIntegration:
    """One native integration: what it needs and how to build its services.

    Attributes:
        id: The capability id, which is also the integration's folder name.
        requires_scopes: The OAuth scopes the integration asks for.
        setup_hint: How the user finishes setting the integration up.
        services: Builds the integration's services, given the session's action
            approver, which gates their destructive actions.
    """

    id: str
    requires_scopes: tuple[str, ...]
    setup_hint: str
    services: ServicesFactory

    @property
    def module(self) -> str:
        """The package that holds the integration."""
        return f"hachi.integrations.{self.id}"


def _google_services(approver: ActionApprover | None) -> tuple[IntegrationService, ...]:
    from hachi.integrations.google import GoogleIntegrationHub

    return (GoogleIntegrationHub(approver=approver),)


def _slack_services(_approver: ActionApprover | None) -> tuple[IntegrationService, ...]:
    from hachi.integrations.slack import SlackChat, SlackWorkspace

    return (SlackChat(), SlackWorkspace())


def _notion_services(_approver: ActionApprover | None) -> tuple[IntegrationService, ...]:
    from hachi.integrations.notion import NotionDatabases, NotionPages

    return (NotionPages(), NotionDatabases())


def _github_services(approver: ActionApprover | None) -> tuple[IntegrationService, ...]:
    from hachi.integrations.github import GitHubIntegrationHub

    return (GitHubIntegrationHub(approver=approver),)


def _gitlab_services(approver: ActionApprover | None) -> tuple[IntegrationService, ...]:
    from hachi.integrations.gitlab import GitLabIntegrationHub

    return (GitLabIntegrationHub(approver=approver),)


def _setup_hint(name: str) -> str:
    return f"Connect {name} in Integrations in the web UI, which `hachi serve` opens."


NATIVE_INTEGRATIONS: tuple[NativeIntegration, ...] = (
    NativeIntegration(
        id="google",
        requires_scopes=("openid", "gmail.readonly", "calendar.readonly", "drive.readonly"),
        setup_hint=_setup_hint("Google"),
        services=_google_services,
    ),
    NativeIntegration(
        id="slack",
        requires_scopes=("channels:history", "chat:write", "users:read"),
        setup_hint=_setup_hint("Slack"),
        services=_slack_services,
    ),
    NativeIntegration(
        id="notion",
        requires_scopes=("read:content", "write:content"),
        setup_hint=_setup_hint("Notion"),
        services=_notion_services,
    ),
    NativeIntegration(
        id="github",
        # Default GitHub OAuth App requests no scope (public data only).
        # Opt into private repository and write access with HACHI_OAUTH_GITHUB_SCOPES
        # or a fine-grained PAT (`hachi secrets --set github_personal_token`).
        requires_scopes=(),
        setup_hint=(
            "Run `gh auth login` on this machine, or create a GitHub OAuth App and set "
            "HACHI_OAUTH_GITHUB_CLIENT_ID and HACHI_OAUTH_GITHUB_CLIENT_SECRET. "
            "For a narrower token, store a fine-grained PAT with "
            "`hachi secrets --set github_personal_token`."
        ),
        services=_github_services,
    ),
    NativeIntegration(
        id="gitlab",
        requires_scopes=("read_user", "read_api", "offline_access"),
        setup_hint=(
            "Create a GitLab OAuth application with read_user, read_api, and "
            "offline_access scopes, or store a personal access token with "
            "`hachi secrets --set gitlab_personal_token`. For self-hosted GitLab, "
            "set HACHI_GITLAB_BASE_URL to your instance URL."
        ),
        services=_gitlab_services,
    ),
)
