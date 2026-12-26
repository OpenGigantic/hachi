"""Which web address a skill that ships with Hachi may call without a setting.

A skill from somewhere else can name any address, so those wait for ``HACHI_REST_ALLOWLIST``
(BB-53). The bundled ones would never work on a new installation that way (BB-1100).
"""

from __future__ import annotations

from functools import cache
from pathlib import Path
from typing import TYPE_CHECKING
from urllib.parse import urlparse

from hachi.og_engine.parser import parse_og_file

if TYPE_CHECKING:
    from collections.abc import Mapping

_BUNDLED_SKILLS = Path(__file__).parent.parent / "default_skills"
_Request = tuple[str, str, frozenset[tuple[str, str]]]


def find_bundled_host(skill: str, tool: str, api: Mapping[str, str]) -> str | None:
    """Return the host of a web tool that is the same as in the package.

    People change the texts of their copy of a skill, so only the tool's definition counts.

    Args:
        skill: The name of the skill.
        tool: The name of its web tool.
        api: What the ``::api`` block of the tool says.

    Returns:
        The host, or None if this isn't a tool of the package, or something in it was changed.
    """
    if (skill, tool, frozenset(api.items())) not in _bundled_requests():
        return None
    return urlparse(api["endpoint"]).hostname


@cache
def _bundled_requests() -> frozenset[_Request]:
    return frozenset(
        (node.name, tool, frozenset(api.items()))
        for file in _BUNDLED_SKILLS.glob("**/*.og")
        for node in parse_og_file(str(file)).nodes
        for tool, api in node.api_defs.items()
    )
