"""Tell which environment variables can let your chats and keys go somewhere else."""

from __future__ import annotations

# A word in the name of a variable that holds an address, a proxy, or the certificates that
# decide which server counts as the right one.
_WORDS = frozenset(
    {
        "ADDR",
        "ADDRESS",
        "BASE",
        "BUNDLE",
        "CA",
        "CERT",
        "CERTS",
        "DOMAIN",
        "ENDPOINT",
        "HOST",
        "HOSTNAME",
        "INDEX",
        "PROXY",
        "REGISTRY",
        "SERVER",
        "TLS",
        "SSL",
        "URI",
        "URL",
        "URLS",
        "WEBHOOK",
    }
)
# These name a person or a chat that gets messages, or open one of Hachi's own guards.
_HACHI_NAMES = frozenset(
    {
        "HACHI_ALLOW_OUTBOUND_SECRETS",
        "HACHI_CHANNEL_ALLOWLIST",
        "HACHI_CORS_ORIGINS",
        "HACHI_GATEWAY_ALLOW_UNAUTHENTICATED",
        "HACHI_GATEWAY_NO_AUTH",
        "HACHI_PERMISSION_TIER",
        "HACHI_REST_ALLOWLIST",
        "HACHI_REST_ALLOW_PRIVATE",
        "HACHI_SANDBOX_IMAGE",
        "HACHI_SANDBOX_NETWORK",
        "HACHI_SMTP_TO",
        "TELEGRAM_CHAT_ID",
    }
)
# These make Hachi, or a program that it starts, run other code or show its encrypted traffic.
_NAMES = frozenset(
    {
        "BASH_ENV",
        "BROWSER",
        "ENV",
        "NODE_OPTIONS",
        "NODE_PATH",
        "PATH",
        "PERL5LIB",
        "PERL5OPT",
        "RUBYLIB",
        "RUBYOPT",
        "SHELL",
        "SSLKEYLOGFILE",
    }
)
_PREFIXES = ("DYLD_", "GIT_", "LD_", "NPM_CONFIG_", "PIP_", "PYTHON", "UV_")


def can_redirect_traffic(name: str) -> bool:
    """Return whether a variable can let chats and keys go somewhere else, judged by its name.

    It is a help for a person who reads a list of names. A variable that isn't recognized can
    still matter, so no other decision may depend on this.

    Args:
        name: The name of the variable, in any case, because ``http_proxy`` works too.
    """
    upper = name.upper()
    return (
        upper in _NAMES | _HACHI_NAMES
        or upper.startswith(_PREFIXES)
        or not _WORDS.isdisjoint(upper.split("_"))
    )
