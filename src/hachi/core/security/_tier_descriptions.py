"""Say what each permission tier does, for every place that shows or offers the tiers.

The texts are here so that the CLI, the setup wizard, and the terminal UI can't disagree.
The web UI has its own in ``frontend/src/lib/ui/safetyLevels.ts``. Change both, and
``docs/guides/configuration.md``, when a tier changes what it does.
"""

from __future__ import annotations

from dataclasses import dataclass
from types import MappingProxyType
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Mapping


@dataclass(frozen=True)
class TierDescription:
    """What one tier does, without the user's ask-before settings, which add to it.

    Attributes:
        summary: One short line for a menu or a table.
        alone: What Hachi does without asking.
        asks_first: What Hachi does only after the user approves it.
        never: What Hachi doesn't do in this tier, whatever the user answers.
    """

    summary: str
    alone: str
    asks_first: str
    never: str


TIER_DESCRIPTIONS: Mapping[str, TierDescription] = MappingProxyType(
    {
        "sandbox": TierDescription(
            summary="Read-only, can't change files or send mail",
            alone="read files in the folders you allow, search and read the web, read the "
            "accounts you connected, and save to its own memory",
            asks_first="nothing, because no approval can allow a change",
            never="change files, run a command that changes something, send messages, or use "
            "MCP tools",
        ),
        "guided": TierDescription(
            summary="Chosen folders, asks before risky actions",
            alone="read and change files in the folders you allow, and run the allowed commands "
            "that are known to be safe",
            asks_first="other folders and commands, deleting a file, sending an email, and "
            "similar actions",
            never="use a folder or a command that is blocked",
        ),
        "unrestricted": TierDescription(
            summary="All files and commands, without asking unless a setting says so",
            alone="read, change, and delete files, run commands, send messages, and use every "
            "MCP server",
            asks_first="nothing",
            never="use a folder or a command that is blocked",
        ),
    }
)
"""The description of every tier, strictest first."""
