"""Loads the skills that a session has: the user's own, and the ones Hachi brings along."""

from __future__ import annotations

import logging
from pathlib import Path

from hachi.og_engine.engine import SkillEngine

logger = logging.getLogger(__name__)

_BUNDLED_SKILLS = Path(__file__).parent.parent / "default_skills"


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
