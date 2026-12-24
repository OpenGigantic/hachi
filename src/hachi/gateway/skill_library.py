"""Loads the skills that a session has: the user's own, and the ones Hachi brings along."""

from __future__ import annotations

import logging
from pathlib import Path

from hachi.core.events import SkillSnapshot
from hachi.og_engine.engine import SkillEngine

logger = logging.getLogger(__name__)

_BUNDLED_SKILLS = Path(__file__).parent.parent / "default_skills"


def list_skills(engine: SkillEngine, limit: int = 100) -> tuple[SkillSnapshot, ...]:
    """Return the skills of a library with how often each was used, most used first."""
    return tuple(
        SkillSnapshot(
            name=str(row.get("name", "")),
            role=str(row.get("role", "")),
            keyword_count=int(row.get("keyword_count", 0) or 0),
            use_count=int(row.get("use_count", 0) or 0),
            last_used=row.get("last_used"),
        )
        for row in engine.get_skill_inventory()[:limit]
    )


def load_skill_library(skills_dir: Path) -> SkillEngine:
    """Load the user's skills from *skills_dir*, and each bundled skill they don't replace.

    A folder that can't be read is left out, so the other one still works.
    """
    engine = SkillEngine(agent_role="orchestrator")
    try:
        engine.load_directory(skills_dir)
    except OSError:
        logger.warning("The skills in %s can't be loaded", skills_dir, exc_info=True)
    try:
        engine.load_defaults(_BUNDLED_SKILLS, overrides_dir=skills_dir)
    except OSError:
        logger.warning("The bundled skills can't be loaded", exc_info=True)
    return engine


def reload_tool_servers(library: SkillEngine) -> SkillEngine:
    """Read the skill files again that declare the tool servers in *library*.

    The sessions of a process share one library, which keeps what the files said when it was
    loaded. A session must not start a server that somebody removed since then (BB-661).

    Returns:
        A library of only those files, without the ones that are gone.
    """
    current = SkillEngine(agent_role="orchestrator")
    for file in dict.fromkeys(node.source_file for node in library.get_nodes_by_role("mcp")):
        if Path(file).exists():
            current.load_file(Path(file))
    return current


def find_tool_server(skills_dir: Path, name: str) -> list[Path]:
    """Return the skill files that declare the tool server *name* now."""
    servers = load_skill_library(skills_dir).get_nodes_by_role("mcp")
    return [Path(server.source_file) for server in servers if server.name == name]
