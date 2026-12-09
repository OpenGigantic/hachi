"""The ObjectGraph skill engine: index .og skills and find the node a query needs.

On boot it scans the user's skills folder, parses every .og file, and builds an
in-memory index. When the agent receives a query, the engine finds the matching skill
node with a keyword lookup, so only that node goes into the context window instead of
every skill.

It also tracks how skills are used:
    - Usage tracking: every load_skill call records a timestamp and increments the
      use_count in a persistent JSON file (skill_usage.json in the brain folder).
    - Stale detection: get_stale_skills() returns skills not used in N days.
    - Analytics: get_usage_report() returns lifecycle stats for all skills.
"""

from hachi.og_engine.engine._authoring import _AuthoringMixin
from hachi.og_engine.engine._base import _EngineBase
from hachi.og_engine.engine._graph import _GraphMixin
from hachi.og_engine.engine._lint import lint_og_file
from hachi.og_engine.engine._search import _SearchMixin
from hachi.og_engine.engine._tokens import (
    ALL_BLOCKS,
    DEFAULT_LOAD_BLOCKS,
    DENSE_TOKEN_BUDGET,
    estimate_tokens,
)
from hachi.og_engine.engine._usage import _UsageMixin


class SkillEngine(_SearchMixin, _AuthoringMixin, _GraphMixin, _UsageMixin, _EngineBase):
    """Central registry, retrieval engine, and lifecycle manager for .og skills.

    Maintains a persistent usage database (JSON) that tracks how often each
    skill is loaded, when it was first/last used, and whether it has gone stale.

    Scope enforcement is applied at query time via ``agent_role``. Nodes with
    ``scope="all"`` or ``scope="public"`` are always visible. Nodes with any
    other scope (e.g. ``"orchestrator"``, ``"admin"``) are only returned when
    ``agent_role`` matches that scope. The default ``"all"`` therefore exposes
    only publicly-visible nodes. Callers that need elevated scopes (e.g. the
    main orchestrator reading ``brain.og``) must pass their role explicitly.
    """

    def with_role(self, agent_role: str) -> "SkillEngine":
        """Return a lightweight read-only view of this engine with a different role.

        The view shares the same underlying node/keyword/file data (no copy) but
        applies scope-filtering for ``agent_role`` on all queries.  Safe for
        concurrent use: the view never mutates shared state.

        Typical use: build one orchestrator-level engine at session boot, then
        create per-sub-agent views with ``engine.with_role(role)`` so each
        sub-agent only sees the skill nodes appropriate to its scope.

        Args:
            agent_role: The role to enforce.  ``"*"`` bypasses all checks;
                ``"orchestrator"`` additionally reveals ``scope=orchestrator``
                nodes; any other value sees only ``scope=all/public`` nodes.

        Returns:
            A new ``SkillEngine`` instance sharing data with this one, with
            ``_agent_role`` set to ``agent_role``.
        """
        view = SkillEngine.__new__(SkillEngine)
        view.__dict__.update(self.__dict__)
        view._agent_role = agent_role
        return view


__all__ = [
    "ALL_BLOCKS",
    "DEFAULT_LOAD_BLOCKS",
    "DENSE_TOKEN_BUDGET",
    "SkillEngine",
    "estimate_tokens",
    "lint_og_file",
]
