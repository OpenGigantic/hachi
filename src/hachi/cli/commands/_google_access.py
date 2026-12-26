"""End Hachi's access to a Google account, and say what Google answered."""

from __future__ import annotations

import json
from dataclasses import dataclass
from typing import TYPE_CHECKING

import httpx
import typer

from hachi.core.security import KeyCopyLeftError, KeyStoreError, find_closed_stores
from hachi.integrations.oauth import OAuthManager
from hachi.integrations.oauth_flow import (
    OAuthTokenStore,
    delete_saved_tokens,
    revoke_saved_tokens,
)

if TYPE_CHECKING:
    from collections.abc import Sequence

    from rich.console import Console

    from hachi.core.security import SecretStore

_PERMISSIONS_PAGE = "https://myaccount.google.com/permissions"


@dataclass(frozen=True, slots=True)
class _Outcome:
    """What became of the access.

    Attributes:
        is_done: Whether nothing is left to do.
        is_revoked: Whether Google confirmed the end of the access for every saved sign-in.
        is_deleted: Whether a sign-in was saved on this computer and is gone.
        message: The same in words, with what to do next.
    """

    is_done: bool
    is_revoked: bool
    is_deleted: bool
    message: str


def revoke_google_access(console: Console, store: SecretStore, *, as_json: bool) -> None:
    """Revoke and delete every saved Google sign-in, and print what became of it.

    Args:
        console: Where to print, unless *as_json* is set.
        store: The store that holds the sign-ins.
        as_json: Whether to print one JSON object to stdout instead.

    Raises:
        typer.Exit: Google didn't confirm, or a sign-in is left on this computer. Status 1.
    """
    outcome = _end_access(store)
    if as_json:
        result = {
            "ok": outcome.is_done,
            "revoked": outcome.is_revoked,
            "deleted": outcome.is_deleted,
            "detail" if outcome.is_done else "error": outcome.message,
        }
        print(json.dumps(result))
    else:
        style = "green" if outcome.is_done else "yellow"
        console.print(outcome.message, style=style, markup=False, soft_wrap=True)
    if not outcome.is_done:
        raise typer.Exit(1)


def _end_access(store: SecretStore) -> _Outcome:
    web_tokens, agent_tokens = OAuthTokenStore(store), OAuthManager(store)
    answers = revoke_saved_tokens("google", web_tokens, agent_tokens)
    is_gone, note = _delete_here(web_tokens, agent_tokens)
    if not answers:
        return _describe_no_sign_in(note or _name_closed_stores())

    is_revoked = all(status == httpx.codes.OK for status in answers)
    sentences = ["Google ended Hachi's access to your account."]
    if not is_revoked:
        what_google_said, what_is_gone = _describe_missing_confirmation(answers)
        sentences = [
            what_google_said,
            what_is_gone if is_gone else "",
            f"Open {_PERMISSIONS_PAGE} to see whether the app that you use for Hachi "
            "still has access, and remove it there.",
        ]
    message = " ".join(filter(None, [*sentences, note]))
    return _Outcome(is_revoked and is_gone, is_revoked, is_gone, message)


def _describe_no_sign_in(problem: str) -> _Outcome:
    if problem:
        message = f"Google wasn't asked to end the access. {problem}"
        return _Outcome(is_done=False, is_revoked=False, is_deleted=False, message=message)
    message = (
        "No Google sign-in is saved on this computer, so there is nothing to revoke. "
        f"Open {_PERMISSIONS_PAGE} to see which apps have access to your account."
    )
    return _Outcome(is_done=True, is_revoked=False, is_deleted=False, message=message)


def _describe_missing_confirmation(answers: Sequence[int | None]) -> tuple[str, str]:
    """Return what Google said, and what to say if the sign-ins are gone from this computer."""
    if httpx.codes.OK in answers:
        # Two sign-ins to one account may be one access, which the first request ended.
        return (
            "Google ended the access of one of the two saved sign-ins, "
            "and didn't confirm it for the other.",
            "Both were deleted from this computer.",
        )
    what_is_gone = "The sign-in was deleted only from this computer."
    refusal = next((status for status in answers if status is not None), None)
    if refusal is None:
        return "Hachi couldn't reach Google to end the access.", what_is_gone
    return f"Google didn't confirm that the access ended (status {refusal}).", what_is_gone


def _delete_here(web_tokens: OAuthTokenStore, agent_tokens: OAuthManager) -> tuple[bool, str]:
    """Delete the saved sign-ins, and return whether they are gone and what else to say."""
    try:
        delete_saved_tokens("google", web_tokens, agent_tokens)
    except KeyCopyLeftError as exc:
        return not exc.is_certain, exc.local_message
    except KeyStoreError as exc:
        return False, f"The sign-in is still saved on this computer. {exc.local_message}"
    return True, ""


def _name_closed_stores() -> str:
    """Name each store that may hold a sign-in and can't be opened, or return ""."""
    return " ".join(
        f"Hachi couldn't look in {closed.place}. {closed.advice}"
        for closed in find_closed_stores("oauth.google")
    )
