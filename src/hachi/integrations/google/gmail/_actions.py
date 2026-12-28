"""The Gmail actions: send, read, search, draft, reply, label, and batch."""

from __future__ import annotations

import base64
import logging
import mimetypes
from email.message import EmailMessage
from email.utils import getaddresses
from pathlib import Path
from typing import Any

from hachi.core.agent import make_idempotency_key
from hachi.core.security import guard_untrusted
from hachi.integrations.google.gmail._content import (
    _extract_message_text,
    _is_404_error,
    _safe_attachment_path,
)
from hachi.integrations.google.service import GoogleService
from hachi.integrations.validators import validate_email, validate_emails

logger = logging.getLogger(__name__)


def _attach_files(msg: EmailMessage, attachment_paths: list[str]) -> str | None:
    """Attach each file to ``msg``, or return why one was rejected.

    UC-MAIL-004: size cap + symlink/traversal guard for every attachment.
    """
    for path_str in attachment_paths:
        safe, result = _safe_attachment_path(path_str)
        if not safe:
            return f"Attachment rejected: {result}"
        path = Path(result)  # a Path on success
        ctype, encoding = mimetypes.guess_type(path)
        if ctype is None or encoding is not None:
            ctype = "application/octet-stream"
        maintype, subtype = ctype.split("/", 1)
        msg.add_attachment(
            path.read_bytes(), maintype=maintype, subtype=subtype, filename=path.name
        )
    return None


def _header(message: dict[str, Any], *names: str) -> str:
    """Return the first of ``names`` that a message has, ignoring case as email does."""
    values: dict[str, str] = {}
    for header in message.get("payload", {}).get("headers", []):
        values.setdefault(header["name"].lower(), header["value"])
    return next((values[name.lower()] for name in names if values.get(name.lower())), "")


def _reply_header(message: dict[str, Any]) -> str:
    """Return the header that names who a reply to this message goes to."""
    if "SENT" in message.get("labelIds", []):
        return _header(message, "To")
    return _header(message, "Reply-To", "From")


class _GmailActions(GoogleService):
    """The Gmail operations each tool calls; GmailService adds the tools."""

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

        if attachment_paths and (rejected := _attach_files(msg, attachment_paths)):
            return rejected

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

        return self._list_messages(params, "Your inbox is empty.")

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

        return self._list_messages(params, f"No emails found matching query: {query}")

    def _list_messages(self, params: dict[str, Any], empty: str) -> str:
        """List the messages a Gmail query returns, one header block each.

        Args:
            params: The Gmail list query, including any page token.
            empty: What to return when nothing matches.

        Returns:
            Formatted email list with a pagination notice when more are available.
        """
        response = self.client.get("/gmail/v1/users/me/messages", params=params)
        messages = response.get("messages", [])
        next_token = response.get("nextPageToken")

        if not messages:
            return empty

        result = []
        for msg in messages:
            msg_id = msg["id"]
            try:
                detail_resp = self.client.get(f"/gmail/v1/users/me/messages/{msg_id}")
            except Exception as exc:  # noqa: BLE001 - skip one message, list the rest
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

        # Fetch the thread to get the latest message headers.
        thread_response = self.client.get(f"/gmail/v1/users/me/threads/{thread_id}")
        messages = [
            m for m in thread_response.get("messages", []) if "DRAFT" not in m.get("labelIds", [])
        ]
        if not messages:
            return f"Thread {thread_id} not found."

        latest_msg = messages[-1]
        message_id = _header(latest_msg, "Message-ID")
        subject = _header(latest_msg, "Subject")
        reply_header = _reply_header(latest_msg)

        # UC-MAIL-002: detect a missing address before sending to empty To:.
        if not reply_header:
            return (
                f"Cannot reply to thread {thread_id}: its last message names no address "
                "to reply to, so the recipient is unknown."
            )

        # The validator takes bare addresses, and a header usually has a name before each one.
        recipients = [address for _, address in getaddresses([reply_header])]
        ok, val = validate_emails(recipients)
        if not ok:
            return f"Cannot reply to thread {thread_id} at {reply_header!r}: {val}"
        to = ", ".join(recipients)

        # UC-MAIL-001: approval gate for the outbound send.
        approved, reason = self.require_approval(
            action="send_email",
            summary=f"Reply to thread {thread_id} (recipient: {to})",
            detail=subject,
        )
        if not approved:
            return f"⛔ Action not approved: {reason}"

        if not subject.startswith("Re:"):
            subject = "Re: " + subject

        msg = EmailMessage()
        msg.set_content(body)
        msg["To"] = to
        msg["Subject"] = subject
        if message_id:
            msg["In-Reply-To"] = message_id
            msg["References"] = message_id

        if attachment_paths and (rejected := _attach_files(msg, attachment_paths)):
            return rejected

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
        except Exception as e:  # noqa: BLE001 - the tool reports the failure to the model
            return f"Failed to archive email: {e!s}"

    def mark_email_read(self, message_id: str) -> str:
        """Mark an email as read."""
        try:
            self.client.post(
                f"/gmail/v1/users/me/messages/{message_id}/modify",
                json_data={"removeLabelIds": ["UNREAD"]},
            )
            return f"Successfully marked email {message_id} as read."
        except Exception as e:  # noqa: BLE001 - the tool reports the failure to the model
            return f"Failed to mark email as read: {e!s}"

    def list_labels(self) -> str:
        """List all Gmail labels (folders)."""
        try:
            response = self.client.get("/gmail/v1/users/me/labels")
            labels = response.get("labels", [])
            if not labels:
                return "No labels found."

            result = ["Available Gmail Labels (Folders):"]
            result.extend(f"- {label.get('name')} (ID: {label.get('id')})" for label in labels)
            return "\n".join(result)
        except Exception as e:  # noqa: BLE001 - the tool reports the failure to the model
            return f"Failed to list labels: {e!s}"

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
        except Exception as e:  # noqa: BLE001 - the tool reports the failure to the model
            return f"Failed to create label: {e!s}"

    def categorize_email(self, message_id: str, label_id: str) -> str:
        """Apply a label to an email (move it to a folder)."""
        try:
            self.client.post(
                f"/gmail/v1/users/me/messages/{message_id}/modify",
                json_data={"addLabelIds": [label_id]},
            )
            return f"Successfully applied label {label_id} to email {message_id}."
        except Exception as e:  # noqa: BLE001 - the tool reports the failure to the model
            return f"Failed to categorize email: {e!s}"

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
        except Exception as exc:  # noqa: BLE001 - the tool reports the failure to the model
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
            except Exception as exc:  # noqa: BLE001 - an unverified message counts as failed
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
        except Exception as e:  # noqa: BLE001 - the tool reports the failure to the model
            if _is_404_error(e):
                try:
                    msg = self.client.get(f"/gmail/v1/users/me/messages/{thread_id}")
                    return self._render_message(msg)
                except Exception as inner:  # noqa: BLE001 - the tool reports the failure to the model
                    return f"Failed to read thread or message {thread_id}: {inner!s}"
            return f"Failed to read thread: {e!s}"
