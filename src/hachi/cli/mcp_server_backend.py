"""Concrete local backend for ``hachi mcp serve`` wiring skills, memory, and runs."""

from __future__ import annotations

import contextlib
from typing import TYPE_CHECKING, Any

from hachi.core.config import load_effective_config
from hachi.core.memory import open_memory
from hachi.core.runtime.state import RunStateView
from hachi.core.runtime.store import RunStateStore
from hachi.gateway.workspace import get_skills_dir
from hachi.og_engine.engine import SkillEngine

if TYPE_CHECKING:
    from pathlib import Path


class LocalHachiMCPBackend:
    """Connects ``HachiMCPServer`` to local skills, memory, durable runs, and optional execution."""

    def __init__(
        self,
        *,
        skills_dir: Path | None = None,
        runs_db_path: Path | None = None,
        allow_invoke: bool = False,
    ) -> None:
        self._skills_dir = skills_dir or get_skills_dir()
        self._runs_db_path = runs_db_path
        self._allow_invoke = allow_invoke

    def _load_engine(self) -> SkillEngine:
        # Expose only public ("all") skills so orchestrator-only brain nodes stay private.
        engine = SkillEngine(agent_role="all")
        if self._skills_dir.is_dir():
            engine.load_directory(self._skills_dir)
        return engine

    def list_skills(self, query: str = "", limit: int = 20) -> list[dict[str, Any]]:
        """List or search public ``.og`` skills."""
        engine = self._load_engine()
        if query.strip():
            return [dict(item) for item in engine.search(query.strip(), top_k=limit)]
        nodes = engine.get_all_nodes()[:limit]
        return [
            {
                "name": node.name,
                "role": node.role or "skill",
                "summary": node.summary or (node.dense or "")[:160],
                "keywords": list(node.keywords),
            }
            for node in nodes
        ]

    def read_skill(self, skill_id: str) -> str | None:
        """Render the public sections of one ``.og`` skill node."""
        engine = self._load_engine()
        node = engine.get_node(skill_id)
        if node is None:
            return None
        parts: list[str] = [f"# {node.name}"]
        if node.summary:
            parts.append(node.summary)
        if node.dense:
            parts.append(node.dense)
        if node.full:
            parts.append(node.full)
        if node.steps:
            parts.append("\n".join(f"- {step}" for step in node.steps))
        return "\n\n".join(parts)

    def search_memory(self, query: str, limit: int = 10) -> list[dict[str, Any]]:
        """Query the configured Hachi memory provider."""
        cfg = load_effective_config()
        provider = open_memory(cfg.memory)
        return [dict(item) for item in provider.search(query, top_k=limit)]

    def list_runs(self, limit: int = 20, status: str | None = None) -> list[dict[str, Any]]:
        """Return recent durable run views from ``RunStateStore``."""
        with contextlib.closing(RunStateStore(db_path=self._runs_db_path)) as store:
            runs = store.list_all(limit=limit)
        views = [RunStateView.from_run_state(run).model_dump(mode="json") for run in runs]
        if status:
            target = status.lower()
            return [item for item in views if str(item.get("status", "")).lower() == target]
        return views

    def get_run(self, run_id: str) -> dict[str, Any] | None:
        """Return one durable run view by id."""
        with contextlib.closing(RunStateStore(db_path=self._runs_db_path)) as store:
            run = store.get(run_id)
        if run is None:
            return None
        return dict(RunStateView.from_run_state(run).model_dump(mode="json"))

    def invoke_skill(self, skill_id: str, prompt: str) -> str:
        """Execute a single agent turn scoped to *skill_id* when invocation is enabled."""
        if not self._allow_invoke:
            raise RuntimeError("Skill invocation is disabled.")
        from hachi.gateway.orchestrator import boot_agent

        agent = boot_agent()
        try:
            return agent.chat(f"Use skill `{skill_id}` to handle this request:\n\n{prompt}")
        finally:
            agent.shutdown()
