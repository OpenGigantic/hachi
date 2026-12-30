"""hachi.sdk: the stable public surface for third-party pack authors.

This namespace re-exports the interfaces that external code may safely import
and depend on. Everything else inside ``hachi`` is internal and subject to
change without notice.

Independently semver'd: the SDK minor version increments independently of the
app release so pack authors can pin ``hachi-og[sdk]`` without pulling in new
app features.

Stable surface (v0.2):
    * Tool authoring:  BootDeps, ToolRegistrar, ToolRegistry, ToolSpec
    * Error hierarchy: HachiError, SDKVersionError
    * Gateway client:  GatewayClient, GatewayError, RuntimeEvent, StreamQuery,
                       stream_events
    * Provider seam:   BaseLLMClient
    * Pack authoring:  OgPackManifest, PackScope, ScheduleBudget, parse_pack_toml,
                       render_consent_sheet
    * Runtime events:  all SESSION_*/TOOL_*/MEMORY_*/MCP_*/CHANNEL_* constants
    * Introspection:   SDK_VERSION, sdk_version(), is_compatible()
"""

from __future__ import annotations

import re

from hachi.client import (
    GatewayClient as GatewayClient,
)
from hachi.client import (
    GatewayError as GatewayError,
)
from hachi.client import (
    RuntimeEvent as RuntimeEvent,
)
from hachi.client import (
    StreamQuery as StreamQuery,
)
from hachi.client import (
    stream_events as stream_events,
)
from hachi.core import events as events
from hachi.core.agent import ToolRegistry as ToolRegistry
from hachi.core.errors import HachiError as HachiError
from hachi.core.llm import BaseLLMClient as BaseLLMClient
from hachi.core.skills import (
    OgPackManifest as OgPackManifest,
)
from hachi.core.skills import (
    PackScope as PackScope,
)
from hachi.core.skills import (
    ScheduleBudget as ScheduleBudget,
)
from hachi.core.skills import (
    parse_pack_toml as parse_pack_toml,
)
from hachi.core.skills import (
    render_consent_sheet as render_consent_sheet,
)
from hachi.tools.registration import (
    BootDeps as BootDeps,
)
from hachi.tools.registration import (
    ToolRegistrar as ToolRegistrar,
)
from hachi.tools.registration import (
    ToolSpec as ToolSpec,
)

__all__ = [
    # Tool authoring
    "BootDeps",
    "ToolRegistrar",
    "ToolRegistry",
    "ToolSpec",
    # Error hierarchy
    "HachiError",
    "SDKVersionError",
    # Gateway client
    "GatewayClient",
    "GatewayError",
    "RuntimeEvent",
    "StreamQuery",
    "stream_events",
    # Provider seam
    "BaseLLMClient",
    # Pack authoring
    "OgPackManifest",
    "PackScope",
    "ScheduleBudget",
    "parse_pack_toml",
    "render_consent_sheet",
    # Runtime events
    "events",
    # Introspection
    "sdk_version",
    "is_compatible",
    "SDK_VERSION",
]

# ---------------------------------------------------------------------------
# Semver introspection
# ---------------------------------------------------------------------------

SDK_VERSION: str = "0.2.0"
"""Current SDK semver string, updated independently of the app release."""

_MIN_APP_VERSION: str = "0.1.0"
_SEMVER_PATTERN = re.compile(r"^(\d+)\.(\d+)(?:\.(\d+))?$")


class SDKVersionError(HachiError, ValueError):
    """Raised when an SDK version string is not a valid MAJOR.MINOR[.PATCH] semver."""


def _parse_semver(version: str) -> tuple[int, int, int]:
    """Parse a strict ``MAJOR.MINOR[.PATCH]`` string into an integer triple.

    Args:
        version: Candidate version string.

    Returns:
        Tuple of ``(major, minor, patch)``.

    Raises:
        SDKVersionError: If *version* is not a valid non-negative semver string.
    """
    match = _SEMVER_PATTERN.match(version)
    if match is None:
        raise SDKVersionError(
            f"Invalid SDK version {version!r}: expected MAJOR.MINOR or MAJOR.MINOR.PATCH"
        )
    major, minor, patch = match.groups()
    return (int(major), int(minor), int(patch) if patch is not None else 0)


def sdk_version() -> str:
    """Return the SDK version string."""
    return SDK_VERSION


def is_compatible(
    required_sdk_version: str,
    *,
    current_sdk_version: str | None = None,
) -> bool:
    """Return True if the SDK satisfies *required_sdk_version* within the same major version.

    Enforces major-version equality and ``(minor, patch) >= required`` (BB-1514).

    Args:
        required_sdk_version: Minimum SDK version string (``"MAJOR.MINOR[.PATCH]"``).
        current_sdk_version: Optional version string to check instead of ``SDK_VERSION``.

    Returns:
        True when the major versions match and the running version is at least
        *required_sdk_version*.

    Raises:
        SDKVersionError: If either version string is not a valid semver string.
    """
    current = _parse_semver(SDK_VERSION if current_sdk_version is None else current_sdk_version)
    required = _parse_semver(required_sdk_version)
    return current[0] == required[0] and current[1:] >= required[1:]
