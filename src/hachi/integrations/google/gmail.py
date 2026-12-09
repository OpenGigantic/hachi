"""Gmail Service Plugin."""

from __future__ import annotations

import base64
import logging
from typing import Any

from hachi.core.agent import ToolRegistry, make_idempotency_key
from hachi.core.security import guard_untrusted
from hachi.integrations.google.service import GoogleService
from hachi.integrations.google.gmail_tools import (
    _MAX_ATTACHMENT_BYTES as _MAX_ATTACHMENT_BYTES,
    _extract_message_text,
    _html_to_text as _html_to_text,
    _is_404_error,
    _safe_attachment_path,
)
from hachi.integrations.validators import validate_email, validate_emails

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# GmailService
# ---------------------------------------------------------------------------


class GmailService(GoogleService):
    """Gmail integration: send, read, search, draft, reply, label, batch."""

    @property
    def required_scopes(self) -> list[str]:
        return ["https://www.googleapis.com/auth/gmail.modify"]

    def send_email(
        self, to: str, subject: str, body: str, attachment_paths: list[str] | None = None
    ) -> str:
        """Send an email via Gmail, optionally with file attachments.

        Args:
            to: Recipient email address (validated before send).
            subject: Email subject line.
            body: Plain-text body.
            attachment_paths: Optional list of absolute local file paths.

        Returns:
            A user-facing success or failure string.
        """
        import mimetypes
        from email.message import EmailMessage

        # UC-MAIL-002: validate recipient before touching the API.
        ok, val = validate_email(to)
        if not ok:
            return f"Invalid recipient address: {val}"
        to = val  # use normalized form

        # UC-MAIL-001: approval gate (destructive / outbound).
        approved, reason = self.require_approval(
            action="send_email",
            summary=f"Send email to {to}",
            detail=subject,
        )
        if not approved:
            return f"⛔ Action not approved: {reason}"

        msg = EmailMessage()
        msg.set_content(body)
        msg["To"] = to
        msg["Subject"] = subject

        if attachment_paths:
            # UC-MAIL-004: size cap + symlink/traversal guard for every attachment.
            for path_str in attachment_paths:
                safe, result = _safe_attachment_path(path_str)
                if not safe:
                    return f"Attachment rejected: {result}"
                path = result  # type: ignore[assignment]  # Path on success
                ctype, encoding = mimetypes.guess_type(path)
                if ctype is None or encoding is not None:
                    ctype = "application/octet-stream"
                maintype, subtype = ctype.split("/", 1)
                with open(path, "rb") as f:
                    msg.add_attachment(
                        f.read(), maintype=maintype, subtype=subtype, filename=path.name
                    )

        raw_msg = base64.urlsafe_b64encode(msg.as_bytes()).decode("utf-8")
        # Key on the LOGICAL message, not raw_msg: MIME boundaries are randomized when
        # attachments are present, so the serialized bytes are not stable across a retry.
        idem = make_idempotency_key(
            "gmail.send", to, f"{subject}\x00{body}\x00{','.join(attachment_paths or [])}"
        )
        self.client.post(
            "/gmail/v1/users/me/messages/send",
            json_data={"raw": raw_msg},
            idempotency_key=idem,
        )
        return f"Email successfully sent to {to}."

    def list_recent_emails(
        self,
        max_results: int = 5,
        page_token: str | None = None,
    ) -> str:
        """List recent emails in the user's Gmail inbox.

        Args:
            max_results: How many messages to fetch (default 5).
            page_token: Optional Gmail pagination token from a previous call.

        Returns:
            Formatted email list with a pagination notice when more are available.
        """
        # UC-MAIL-003: accept page_token, surface nextPageToken to caller.
        params: dict[str, Any] = {"maxResults": max_results, "q": "in:inbox"}
        if page_token:
            params["pageToken"] = page_token

        response = self.client.get("/gmail/v1/users/me/messages", params=params)
        messages = response.get("messages", [])
        next_token = response.get("nextPageToken")

        if not messages:
            return "Your inbox is empty."

        result = []
        for msg in messages:
            msg_id = msg["id"]
            try:
                detail_resp = self.client.get(f"/gmail/v1/users/me/messages/{msg_id}")
            except Exception as exc:
                logger.warning("Failed to fetch detail for message %s: %s", msg_id, exc)
                continue
            headers = detail_resp.get("payload", {}).get("headers", [])

            subject = next((h["value"] for h in headers if h["name"] == "Subject"), "No Subject")
            sender = next((h["value"] for h in headers if h["name"] == "From"), "Unknown")
            thread_id = detail_resp.get("threadId", msg_id)
            result.append(
                f"From: {sender}\nSubject: {subject}\n"
                f"Message-ID: {msg_id}\nThread-ID: {thread_id}\n---"
            )

        output = "\n".join(result)
        if next_token:
            output += (
                f"\n\n[Showing first {len(result)} result(s); more are available. "
                f"Pass page_token={next_token!r} to fetch the next page, "
                "or refine your query to narrow results.]"
            )
        return output

    def search_emails(
        self,
        query: str,
        max_results: int = 5,
        page_token: str | None = None,
    ) -> str:
        """Search the user's Gmail using standard Gmail query syntax.

        Args:
            query: Gmail search query (e.g. ``'from:boss has:attachment'``).
            max_results: How many results to return (default 5).
            page_token: Optional Gmail pagination token from a previous call.

        Returns:
            Formatted email list with a pagination notice when more are available.
        """
        # UC-MAIL-003: accept page_token, surface nextPageToken to caller.
        params: dict[str, Any] = {"maxResults": max_results, "q": query}
        if page_token:
            params["pageToken"] = page_token

        response = self.client.get("/gmail/v1/users/me/messages", params=params)
        messages = response.get("messages", [])
        next_token = response.get("nextPageToken")

        if not messages:
            return f"No emails found matching query: {query}"

        result = []
        for msg in messages:
            msg_id = msg["id"]
            try:
                detail_resp = self.client.get(f"/gmail/v1/users/me/messages/{msg_id}")
            except Exception as exc:
                logger.warning("Failed to fetch detail for message %s: %s", msg_id, exc)
                continue
            headers = detail_resp.get("payload", {}).get("headers", [])

            subject = next((h["value"] for h in headers if h["name"] == "Subject"), "No Subject")
            sender = next((h["value"] for h in headers if h["name"] == "From"), "Unknown")
            thread_id = detail_resp.get("threadId", msg_id)
            result.append(
                f"From: {sender}\nSubject: {subject}\n"
                f"Message-ID: {msg_id}\nThread-ID: {thread_id}\n---"
            )

        output = "\n".join(result)
        if next_token:
            output += (
                f"\n\n[Showing first {len(result)} result(s); more are available. "
                f"Pass page_token={next_token!r} to fetch the next page, "
                "or refine your query to narrow results.]"
            )
        return output

    def create_draft(self, to: str, subject: str, body: str) -> str:
        """Create an email draft without sending it.

        Args:
            to: Recipient email address (validated before draft creation).
            subject: Email subject line.
            body: Plain-text body.

        Returns:
            A user-facing success or failure string including the draft ID.
        """
        import base64 as _b64
        from email.message import EmailMessage

        # UC-MAIL-002: validate recipient.
        ok, val = validate_email(to)
        if not ok:
            return f"Invalid recipient address: {val}"
        to = val

        msg = EmailMessage()
        msg.set_content(body)
        msg["To"] = to
        msg["Subject"] = subject

        raw_msg = _b64.urlsafe_b64encode(msg.as_bytes()).decode("utf-8")

        response = self.client.post(
            "/gmail/v1/users/me/drafts", json_data={"message": {"raw": raw_msg}}
        )
        draft_id = response.get("id", "Unknown")
        return f"Draft created successfully. Draft ID: {draft_id}"

    def reply_thread(
        self, thread_id: str, body: str, attachment_paths: list[str] | None = None
    ) -> str:
        """Reply to an existing email thread, optionally with attachments.

        Args:
            thread_id: The ID of the thread to reply to.
            body: Plain-text reply body.
            attachment_paths: Optional list of absolute local file paths.

        Returns:
            A user-facing success or failure string.
        """
        import base64 as _b64
        import mimetypes
        from email.message import EmailMessage

        # Fetch the thread to get the latest message headers.
        thread_response = self.client.get(f"/gmail/v1/users/me/threads/{thread_id}")
        messages = thread_response.get("messages", [])
        if not messages:
            return f"Thread {thread_id} not found."

        latest_msg = messages[-1]
        headers = latest_msg.get("payload", {}).get("headers", [])

        message_id = next((h["value"] for h in headers if h["name"] == "Message-ID"), "")
        subject = next((h["value"] for h in headers if h["name"] == "Subject"), "")
        sender = next((h["value"] for h in headers if h["name"] == "From"), "")

        # UC-MAIL-002: detect missing From header before sending to empty To:.
        if not sender:
            return (
                f"Cannot reply to thread {thread_id}: the original message has no From: "
                "header, so the reply recipient is unknown."
            )

        # Validate the extracted sender address.
        ok, val = validate_emails([sender])
        if not ok:
            return (
                f"Cannot reply to thread {thread_id}: the original From: header "
                f"({sender!r}) is not a valid email address — {val}"  # prose: ignore
            )

        # UC-MAIL-001: approval gate for the outbound send.
        approved, reason = self.require_approval(
            action="send_email",
            summary=f"Reply to thread {thread_id} (recipient: {sender})",
            detail=subject,
        )
        if not approved:
            return f"⛔ Action not approved: {reason}"

        if not subject.startswith("Re:"):
            subject = "Re: " + subject

        msg = EmailMessage()
        msg.set_content(body)
        msg["To"] = sender
        msg["Subject"] = subject
        if message_id:
            msg["In-Reply-To"] = message_id
            msg["References"] = message_id

        if attachment_paths:
            # UC-MAIL-004: size cap + symlink/traversal guard.
            for path_str in attachment_paths:
                safe, result = _safe_attachment_path(path_str)
                if not safe:
                    return f"Attachment rejected: {result}"
                path = result  # type: ignore[assignment]
                ctype, encoding = mimetypes.guess_type(path)
                if ctype is None or encoding is not None:
                    ctype = "application/octet-stream"
                maintype, subtype = ctype.split("/", 1)
                with open(path, "rb") as f:
                    msg.add_attachment(
                        f.read(), maintype=maintype, subtype=subtype, filename=path.name
                    )

        raw_msg = _b64.urlsafe_b64encode(msg.as_bytes()).decode("utf-8")
        self.client.post(
            "/gmail/v1/users/me/messages/send",
            json_data={"raw": raw_msg, "threadId": thread_id},
            idempotency_key=make_idempotency_key("gmail.reply", thread_id, body),
        )
        return f"Successfully replied to thread {thread_id}."

    def archive_email(self, message_id: str) -> str:
        """Archive an email by removing it from INBOX without deleting it."""
        try:
            self.client.post(
                f"/gmail/v1/users/me/messages/{message_id}/modify",
                json_data={"removeLabelIds": ["INBOX"]},
            )
            return f"Successfully archived email {message_id}."
        except Exception as e:
            return f"Failed to archive email: {str(e)}"

    def mark_email_read(self, message_id: str) -> str:
        """Mark an email as read."""
        try:
            self.client.post(
                f"/gmail/v1/users/me/messages/{message_id}/modify",
                json_data={"removeLabelIds": ["UNREAD"]},
            )
            return f"Successfully marked email {message_id} as read."
        except Exception as e:
            return f"Failed to mark email as read: {str(e)}"

    def list_labels(self) -> str:
        """List all Gmail labels (folders)."""
        try:
            response = self.client.get("/gmail/v1/users/me/labels")
            labels = response.get("labels", [])
            if not labels:
                return "No labels found."

            result = ["Available Gmail Labels (Folders):"]
            for label in labels:
                result.append(f"- {label.get('name')} (ID: {label.get('id')})")
            return "\n".join(result)
        except Exception as e:
            return f"Failed to list labels: {str(e)}"

    def create_label(self, label_name: str) -> str:
        """Create a new Gmail label (folder)."""
        try:
            response = self.client.post(
                "/gmail/v1/users/me/labels",
                json_data={
                    "name": label_name,
                    "labelListVisibility": "labelShow",
                    "messageListVisibility": "show",
                },
            )
            label_id = response.get("id")
            return f"Successfully created label '{label_name}' with ID: {label_id}"
        except Exception as e:
            return f"Failed to create label: {str(e)}"

    def categorize_email(self, message_id: str, label_id: str) -> str:
        """Apply a label to an email (move it to a folder)."""
        try:
            self.client.post(
                f"/gmail/v1/users/me/messages/{message_id}/modify",
                json_data={"addLabelIds": [label_id]},
            )
            return f"Successfully applied label {label_id} to email {message_id}."
        except Exception as e:
            return f"Failed to categorize email: {str(e)}"

    def batch_categorize_emails(self, message_ids: list[str], label_id: str) -> str:
        """Apply a label to multiple emails simultaneously.

        UC-MAIL-007: The Gmail batchModify endpoint returns a 204 No-Content on
        full success but does *not* return per-message results.  When the batch
        call itself raises (e.g. on a 400 with a list of failed IDs in the body),
        we surface the details rather than reporting full success.  We also
        individually verify a sample when the batch returns without error to catch
        any partial failures the API silently swallows.

        Args:
            message_ids: List of Gmail message IDs to label.
            label_id: The label ID to apply.

        Returns:
            A user-facing string with the success count and any failure details.
        """
        try:
            self.client.post(
                "/gmail/v1/users/me/messages/batchModify",
                json_data={"ids": message_ids, "addLabelIds": [label_id]},
            )
        except Exception as exc:
            # The batchModify API can return a 400 with a body listing failed IDs.
            # Expose whatever the client captured rather than hiding it.
            return (
                f"Batch categorize partially or fully failed for label {label_id}: {exc}\n"
                f"Attempted message IDs: {message_ids}"
            )

        # batchModify is fire-and-forget at the HTTP level (204 No Content on success).
        # Verify individual messages to surface silent partial failures.
        failed: list[str] = []
        for msg_id in message_ids:
            try:
                detail = self.client.get(f"/gmail/v1/users/me/messages/{msg_id}?format=minimal")
                applied_labels: list[str] = detail.get("labelIds", [])
                if label_id not in applied_labels:
                    failed.append(msg_id)
            except Exception as exc:
                logger.warning("Could not verify label application for %s: %s", msg_id, exc)
                failed.append(msg_id)

        if failed:
            return (
                f"Label {label_id} applied to {len(message_ids) - len(failed)} of "
                f"{len(message_ids)} emails; {len(failed)} failed or could not be verified: "
                + ", ".join(failed)
            )

        return f"Successfully applied label {label_id} to {len(message_ids)} emails."

    def _render_message(self, msg: dict[str, Any]) -> str:
        """Format one Gmail message as ``--- header ---`` + readable body.

        The body is passed through :func:`guard_untrusted` so the model treats
        inbound email content as data rather than instructions.
        """
        payload = msg.get("payload", {})
        headers = payload.get("headers", [])
        sender = next((h["value"] for h in headers if h["name"] == "From"), "Unknown")
        date = next((h["value"] for h in headers if h["name"] == "Date"), "Unknown")
        raw_body = _extract_message_text(payload)

        # UC-MAIL-006: frame inbound content as untrusted data.
        body, _flagged = guard_untrusted(raw_body, source=f"email from {sender}")

        return f"--- Message from {sender} on {date} ---\n{body}\n"

    def read_email_thread(self, thread_id: str) -> str:
        """Read and extract text from an entire email thread.

        Falls back to reading ``thread_id`` as a single message ID when the
        thread endpoint returns HTTP 404. The model often passes a Message-ID
        where a Thread-ID is expected, and both are interchangeable hex IDs.

        UC-MAIL-005: The 404 check uses the HTTP status code embedded in the
        RuntimeError message (``"Google API error 404 for …"``), not a substring
        match on the full error string, which can match "404" inside an ID.
        """
        try:
            thread_response = self.client.get(f"/gmail/v1/users/me/threads/{thread_id}")
            messages = thread_response.get("messages", [])
            if not messages:
                return f"Thread {thread_id} not found."
            return "\n".join(self._render_message(msg) for msg in messages)
        except Exception as e:
            if _is_404_error(e):
                try:
                    msg = self.client.get(f"/gmail/v1/users/me/messages/{thread_id}")
                    return self._render_message(msg)
                except Exception as inner:
                    return f"Failed to read thread or message {thread_id}: {str(inner)}"
            return f"Failed to read thread: {str(e)}"

    def register_tools(self, registry: ToolRegistry) -> None:
        from hachi.integrations.google.gmail_tools import register_gmail_tools

        register_gmail_tools(self, registry)
