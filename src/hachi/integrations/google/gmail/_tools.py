"""GmailService: the Gmail scopes and the tools that expose each action."""

from __future__ import annotations

from typing import TYPE_CHECKING

from hachi.integrations.google.gmail._actions import _GmailActions

if TYPE_CHECKING:
    from hachi.core.agent import ToolRegistry


class GmailService(_GmailActions):
    """Gmail integration: send, read, search, draft, reply, label, batch."""

    @property
    def required_scopes(self) -> list[str]:
        return ["https://www.googleapis.com/auth/gmail.modify"]

    def register_tools(self, registry: ToolRegistry) -> None:
        """Register Gmail tools into the agent's tool registry."""
        registry.register(
            {
                "name": "google_send_email",
                "description": "Send an email via Gmail, optionally with file attachments.",
                "input_schema": {
                    "type": "object",
                    "properties": {
                        "to": {"type": "string", "description": "Recipient email address"},
                        "subject": {"type": "string"},
                        "body": {"type": "string"},
                        "attachment_paths": {
                            "type": "array",
                            "items": {"type": "string"},
                            "description": (
                                "Optional list of absolute paths to local files to attach"
                            ),
                        },
                    },
                    "required": ["to", "subject", "body"],
                },
            },
            self.send_email,
        )

        registry.register(
            {
                "name": "google_list_emails",
                "description": "List the most recent emails in the user's Gmail inbox.",
                "input_schema": {
                    "type": "object",
                    "properties": {
                        "max_results": {"type": "integer"},
                        "page_token": {
                            "type": "string",
                            "description": (
                                "Optional pagination token returned by a previous call "
                                "to fetch the next page of results."
                            ),
                        },
                    },
                },
            },
            self.list_recent_emails,
        )

        registry.register(
            {
                "name": "google_search_emails",
                "description": (
                    "Search the user's Gmail using advanced query syntax"
                    " (e.g., 'from:boss has:attachment')."
                ),
                "input_schema": {
                    "type": "object",
                    "properties": {
                        "query": {"type": "string", "description": "Gmail search query"},
                        "max_results": {"type": "integer"},
                        "page_token": {
                            "type": "string",
                            "description": (
                                "Optional pagination token returned by a previous call "
                                "to fetch the next page of results."
                            ),
                        },
                    },
                    "required": ["query"],
                },
            },
            self.search_emails,
        )

        registry.register(
            {
                "name": "google_create_draft",
                "description": (
                    "Create an email draft without sending it. Use this when you want"
                    " the user to review the email before it goes out."
                ),
                "input_schema": {
                    "type": "object",
                    "properties": {
                        "to": {"type": "string", "description": "Recipient email address"},
                        "subject": {"type": "string"},
                        "body": {"type": "string"},
                    },
                    "required": ["to", "subject", "body"],
                },
            },
            self.create_draft,
        )

        registry.register(
            {
                "name": "google_reply_thread",
                "description": (
                    "Reply directly to an existing email thread. You must provide the exact"
                    " thread_id retrieved from list_emails or search_emails."
                ),
                "input_schema": {
                    "type": "object",
                    "properties": {
                        "thread_id": {
                            "type": "string",
                            "description": "The ID of the thread to reply to",
                        },
                        "body": {"type": "string", "description": "The body of your reply"},
                        "attachment_paths": {
                            "type": "array",
                            "items": {"type": "string"},
                            "description": (
                                "Optional list of absolute paths to local files to attach"
                            ),
                        },
                    },
                    "required": ["thread_id", "body"],
                },
            },
            self.reply_thread,
        )

        registry.register(
            {
                "name": "google_read_email_thread",
                "description": (
                    "Extract the raw plain-text content from an entire email thread."
                    " Use this to read the full context of an email before replying or summarizing."
                ),
                "input_schema": {
                    "type": "object",
                    "properties": {
                        "thread_id": {
                            "type": "string",
                            "description": "The ID of the thread to read",
                        }
                    },
                    "required": ["thread_id"],
                },
            },
            self.read_email_thread,
        )

        registry.register(
            {
                "name": "google_archive_email",
                "description": (
                    "Safely archive an email (removes it from the INBOX without deleting it"
                    " permanently). Use this for cleaning up the user's inbox after reading"
                    " newsletters or completed threads."
                ),
                "input_schema": {
                    "type": "object",
                    "properties": {
                        "message_id": {
                            "type": "string",
                            "description": "The ID of the message to archive",
                        }
                    },
                    "required": ["message_id"],
                },
            },
            self.archive_email,
        )

        registry.register(
            {
                "name": "google_mark_email_read",
                "description": "Mark an email as read to clear the notification.",
                "input_schema": {
                    "type": "object",
                    "properties": {
                        "message_id": {
                            "type": "string",
                            "description": "The ID of the message to mark as read",
                        }
                    },
                    "required": ["message_id"],
                },
            },
            self.mark_email_read,
        )

        registry.register(
            {
                "name": "google_list_gmail_labels",
                "description": (
                    "List all Gmail labels (folders). Use this to find the exact Label ID"
                    " before categorizing an email."
                ),
                "input_schema": {"type": "object", "properties": {}},
            },
            self.list_labels,
        )

        registry.register(
            {
                "name": "google_create_gmail_label",
                "description": (
                    "Create a new Gmail label (folder) to help organize the user's inbox"
                    " (e.g. 'Newsletters', 'Finance')."
                ),
                "input_schema": {
                    "type": "object",
                    "properties": {
                        "label_name": {
                            "type": "string",
                            "description": "The name of the new label/folder",
                        }
                    },
                    "required": ["label_name"],
                },
            },
            self.create_label,
        )

        registry.register(
            {
                "name": "google_categorize_email",
                "description": (
                    "Apply a specific label to an email to categorize it. You must fetch the"
                    " label_id first using google_list_gmail_labels or google_create_gmail_label."
                ),
                "input_schema": {
                    "type": "object",
                    "properties": {
                        "message_id": {
                            "type": "string",
                            "description": "The ID of the email message",
                        },
                        "label_id": {
                            "type": "string",
                            "description": "The ID of the label to apply",
                        },
                    },
                    "required": ["message_id", "label_id"],
                },
            },
            self.categorize_email,
        )

        registry.register(
            {
                "name": "google_batch_categorize_emails",
                "description": (
                    "Apply a specific label to multiple emails at once. This is highly optimized"
                    " and should ALWAYS be used instead of google_categorize_email when organizing"
                    " multiple emails into the same folder."
                ),
                "input_schema": {
                    "type": "object",
                    "properties": {
                        "message_ids": {
                            "type": "array",
                            "items": {"type": "string"},
                            "description": "A list of email message IDs to categorize",
                        },
                        "label_id": {
                            "type": "string",
                            "description": "The ID of the label to apply",
                        },
                    },
                    "required": ["message_ids", "label_id"],
                },
            },
            self.batch_categorize_emails,
        )
