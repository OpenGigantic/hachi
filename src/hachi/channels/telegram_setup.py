"""Guided, persisted setup for the local Telegram channel.

Mirrors the OpenClaw experience: a user creates a bot with @BotFather, runs one
command, pastes the token, and starts chatting with Hachi from Telegram, with no
deployment and no public URL (Telegram long-polling reaches *out* from the
machine). The token is stored in the OS credential vault (so it survives
restarts without living in a shell profile), and the optional chat-id allowlist
is persisted to the global config.

Everything here is pure/persistence logic with no console I/O, so it is unit
tested without a network or a TTY; the interactive prompt lives in the CLI.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from hachi.core.config import (
    HachiPaths,
    edit_saved_settings,
    load_effective_config,
    read_env,
)
from hachi.core.security import CredentialVault
from hachi.integrations.oauth_flow import find_apikey_credential

if TYPE_CHECKING:
    from collections.abc import Mapping

#: Logical key the bot token is stored under in the credential vault. Matches the
#: ``<service>_<kind>`` convention used by ``slack_bot_token`` / ``notion_api_key``.
TELEGRAM_TOKEN_KEY = "telegram_bot_token"  # noqa: S105 - a vault key name, not a secret

#: Conventional environment variable, also accepted as a token source.
TELEGRAM_TOKEN_ENV = "TELEGRAM_BOT_TOKEN"  # noqa: S105 - an env var name, not a secret


def parse_allowlist(raw: str | None) -> list[str]:
    """Split a user-entered allowlist into clean chat ids.

    Accepts comma- and/or whitespace-separated ids so ``"111, 222"`` and
    ``"111 222"`` both work. Pure.
    """
    if not raw:
        return []
    normalized = raw.replace(",", " ")
    return [token for token in normalized.split() if token]


def looks_like_token(token: str | None) -> bool:
    """Cheap shape check for a Telegram bot token (``<digits>:<rest>``).

    Catches the common paste mistake (an id or empty string) before we try to
    use it. Not a validation of liveness; that needs a network call.
    """
    if not token:
        return False
    head, sep, tail = token.partition(":")
    return bool(sep) and head.isdigit() and len(tail) >= 20


def resolve_token(
    explicit: str | None = None,
    *,
    vault: CredentialVault | None = None,
    env: Mapping[str, str] | None = None,
) -> str | None:
    """Resolve the bot token from the highest-priority available source.

    Priority: explicit ``--token`` flag → ``TELEGRAM_BOT_TOKEN`` env → vault, where a token
    from the web UI comes before one from the setup or ``hachi set``.
    Returns ``None`` when no token is configured anywhere.
    """
    if explicit and explicit.strip():
        return explicit.strip()

    from_env = env.get(TELEGRAM_TOKEN_ENV) if env is not None else read_env(TELEGRAM_TOKEN_ENV)
    if from_env and from_env.strip():
        return from_env.strip()

    vault = vault or CredentialVault()
    try:
        found = find_apikey_credential(vault, "telegram", TELEGRAM_TOKEN_KEY)
    except Exception:  # noqa: BLE001 - an unreadable vault means no token
        return None
    return found[1] if found is not None else None


def save_token(token: str, *, vault: CredentialVault | None = None) -> None:
    """Persist the bot token to the credential vault, also over one from the web UI."""
    cleaned = (token or "").strip()
    if not cleaned:
        raise ValueError("Telegram bot token cannot be empty")
    vault = vault or CredentialVault()
    vault.set_token(TELEGRAM_TOKEN_KEY, cleaned)
    found = find_apikey_credential(vault, "telegram", TELEGRAM_TOKEN_KEY)
    if found is not None and found[0] != TELEGRAM_TOKEN_KEY:
        # The web UI's copy is read first, so an old one would win over this token.
        vault.set_token(found[0], cleaned)


def load_allowlist(*, paths: HachiPaths | None = None) -> list[str]:
    """Return the persisted Telegram chat-id allowlist (empty = no restriction)."""
    config = load_effective_config(paths=paths)
    return list(config.channels.telegram.allowlist)


def save_allowlist(allowlist: list[str], *, paths: HachiPaths | None = None) -> None:
    """Persist the Telegram chat-id allowlist to the global config."""
    with edit_saved_settings(paths) as config:
        config.channels.telegram.allowlist = [
            str(entry).strip() for entry in allowlist if str(entry).strip()
        ]
