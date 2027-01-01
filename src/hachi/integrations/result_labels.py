"""Label what integrations return as untrusted data before the model reads it.

Mail, chat messages, pages, issues, and code can hold text that somebody else wrote. The
label goes on where an integration registers its tools, so a new integration has it too.
"""

from __future__ import annotations

import functools
from typing import TYPE_CHECKING

from hachi.core.agent import ToolRegistry
from hachi.core.security import guard_untrusted

if TYPE_CHECKING:
    from collections.abc import Callable

    from hachi.integrations.service import IntegrationService

# Tools that return only Hachi's own words: what it did, or why it didn't. A label tells
# the model not to follow the text, and it has to follow "Action not approved".
# google_reply_thread isn't here, because it can quote the message that it answers.
_CONFIRMING_TOOLS = frozenset(
    {
        "github_comment_on_issue",
        "github_comment_on_pull_request",
        "github_create_branch",
        "github_create_issue",
        "github_create_or_update_file",
        "github_create_pull_request",
        "github_merge_pull_request",
        "github_update_issue",
        "gitlab_comment_on_issue",
        "gitlab_comment_on_merge_request",
        "gitlab_create_issue",
        "gitlab_create_merge_request",
        "gitlab_merge_merge_request",
        "google_append_doc_text",
        "google_append_sheet_row",
        "google_archive_email",
        "google_batch_categorize_emails",
        "google_categorize_email",
        "google_complete_task",
        "google_create_contact",
        "google_create_doc",
        "google_create_draft",
        "google_create_event",
        "google_create_folder",
        "google_create_gmail_label",
        "google_create_recurring_event",
        "google_create_sheet",
        "google_create_task",
        "google_delete_contact",
        "google_delete_event",
        "google_delete_task",
        "google_mark_email_read",
        "google_monitor_meeting",
        "google_move_file",
        "google_send_email",
        "google_share_file",
        "google_trash_file",
        "google_update_contact",
        "google_update_event",
        "google_update_task",
        "google_upload_file",
        "notion_append_to_page",
        "notion_archive_page",
        "notion_create_page",
        "slack_add_reaction",
        "slack_send_message",
        "slack_upload_file",
    }
)


def _labeled(handler: Callable[..., object], source: str) -> Callable[..., str]:
    """Return *handler* with everything it returns labeled as data from *source*."""

    @functools.wraps(handler)
    def call(*args: object, **tool_input: object) -> str:
        return guard_untrusted(str(handler(*args, **tool_input)), source=source)[0]

    return call


def register_labeled_tools(service: IntegrationService, registry: ToolRegistry) -> None:
    """Register a service's tools, with the results labeled unless a tool only confirms.

    Args:
        service: The integration service that has the tools.
        registry: The agent's tool registry.
    """
    own = ToolRegistry()
    service.register_tools(own)
    for schema in own.get_schemas():
        name = str(schema["name"])
        handler = own._tools[name]
        if name not in _CONFIRMING_TOOLS:
            handler = _labeled(handler, name)
        registry.register(schema, handler, group=own._groups[name])
