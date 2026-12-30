"""New titles for saved sessions, for ``hachi session retitle``."""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from typing import TYPE_CHECKING

from hachi.core.agent import SpendCapReachedError, cap_job_client
from hachi.core.sessions import generate_title

if TYPE_CHECKING:
    from collections.abc import Iterable

    from rich.console import Console

    from hachi.core.llm import BaseLLMClient
    from hachi.core.sessions import SessionStore


@dataclass(slots=True)
class RetitleReport:
    """What happened to each session.

    Attributes:
        titled: The ``id`` and new ``title`` of each session that got one.
        refused: The ``id`` of each session whose call a spending cap refused, and the
            ``reason``.
    """

    titled: list[dict[str, str]] = field(default_factory=list)
    refused: list[dict[str, str]] = field(default_factory=list)

    def show(self, console: Console, *, as_json: bool) -> None:
        """Print the report, as JSON or as one line per session."""
        if as_json:
            report = {
                "retitled": len(self.titled),
                "sessions": self.titled,
                "refused": self.refused,
            }
            print(json.dumps(report, indent=2))
            return
        if self.titled:
            console.print(f"[green]Titled[/green] {len(self.titled)} session(s):")
        for session in self.titled:
            console.print(f"  [cyan]{session['id'][:12]}[/cyan]  {session['title']}")
        if self.refused:
            reason = self.refused[0]["reason"]
            console.print(f"[yellow]{len(self.refused)} got no new title:[/yellow] {reason}")
        if not self.titled and not self.refused:
            console.print(
                "[dim]Nothing to retitle: targeted sessions are already titled "
                "(use --force to overwrite).[/dim]"
            )


def retitle_sessions(
    store: SessionStore, session_ids: Iterable[str], client: BaseLLMClient | None, *, force: bool
) -> RetitleReport:
    """Give each session a new title, unless it has one and *force* is off.

    Args:
        store: The database that holds the sessions.
        session_ids: The sessions to name.
        client: The client for the title calls, or None to use the start of the first message.
        force: Whether to replace a title.
    """
    report = RetitleReport()
    for session_id in session_ids:
        session = store.get_session(session_id) or {}
        if (session.get("title") or "").strip() and not force:
            continue
        try:
            title = _generate_title(store, session_id, client)
        except SpendCapReachedError as exc:
            report.refused.append({"id": session_id, "reason": str(exc)})
            continue
        if title:
            store.set_session_title(session_id, title)
            report.titled.append({"id": session_id, "title": title})
    return report


def _generate_title(store: SessionStore, session_id: str, client: BaseLLMClient | None) -> str:
    """Return a title, or an empty string for a session without a message from the user.

    Raises:
        SpendCapReachedError: If a spending cap refused the call.
    """
    first = {"user": "", "assistant": ""}
    for message in store.get_session_messages(session_id, limit=10):
        role = str(message.get("role"))
        if role in first and not first[role]:
            first[role] = str(message.get("content") or "")
    if not first["user"].strip():
        return ""
    if client is None:
        return generate_title(first["user"], first["assistant"])
    # Only the daily cap applies: the session's own caps were for its conversation.
    capped = cap_job_client(client, None, "a session title", ledger_feature="titling")
    title = generate_title(first["user"], first["assistant"], llm_client=capped)
    if capped.refusal is not None:  # generate_title answers with a fallback instead
        raise SpendCapReachedError(capped.refusal)
    return title
