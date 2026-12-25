"""File metadata, changelogs, traverse hints, and the skill dependency graph."""

from pathlib import Path
from typing import Any

from hachi.og_engine.engine._base import _EngineBase
from hachi.og_engine.parser import OGFile, OGNode


class _GraphMixin(_EngineBase):
    """Read file-level metadata and walk the dependencies between skills."""

    def _file_is_visible(self, og_file: OGFile) -> bool:
        """Return True when this engine's agent role may inspect *og_file* (BB-365)."""
        if self._agent_role == "*" or not og_file.nodes:
            return True
        return any(self._is_visible(node) for node in og_file.nodes)

    def _file_is_fully_visible(self, og_file: OGFile) -> bool:
        """Return True when every node in *og_file* is visible to this engine (BB-365)."""
        if self._agent_role == "*" or not og_file.nodes:
            return True
        return all(self._is_visible(node) for node in og_file.nodes)

    def _changelog_entry_is_visible(self, og_file: OGFile, target: str) -> bool:
        """Return False when a changelog *target* names a node hidden from this role."""
        node_ref = target.strip()
        if node_ref.startswith("node[") and node_ref.endswith("]"):
            node_ref = node_ref[len("node[") : -1].strip()
        else:
            return True
        filepath = og_file.source_file
        stem = Path(filepath).stem if filepath else ""
        for node in og_file.nodes:
            if node_ref not in {node.name, f"{stem}:{node.name}"}:
                continue
            return self._is_visible(node)
        return True

    def get_file_index(self, filepath: str) -> str:
        """Return the formatted ::index routing table for a specific .og file.

        This is designed for injection into a sub-agent's system prompt so it
        has a complete, token-efficient map of the file's contents (~30 tokens)
        before reading any node bodies.

        Args:
            filepath: The absolute path to the .og file.

        Returns:
            A formatted index string, or empty string if no index exists.
        """
        og_file = self._files.get(filepath)
        if not og_file or not self._file_is_visible(og_file):
            return ""
        if self._agent_role == "*" or not og_file.index:
            return og_file.get_index_prompt()
        node_by_name = {node.name: node for node in og_file.nodes}
        visible_entries = [
            entry
            for entry in og_file.index
            if entry.node_id not in node_by_name or self._is_visible(node_by_name[entry.node_id])
        ]
        if not visible_entries:
            return ""
        if len(visible_entries) == len(og_file.index):
            return og_file.get_index_prompt()
        filtered = og_file.model_copy(update={"index": visible_entries})
        return filtered.get_index_prompt()

    def get_file_meta(self, filepath: str) -> dict[str, str] | None:
        """Return the ::meta block for a specific .og file.

        Args:
            filepath: The absolute path to the .og file.

        Returns:
            A dict of metadata fields, or None if the file is not loaded.
        """
        og_file = self._files.get(filepath)
        if og_file and og_file.meta and self._file_is_fully_visible(og_file):
            return og_file.meta.model_dump()
        return None

    def get_file_changelog(self, filepath: str) -> list[dict[str, str]]:
        """Return the ::changelog entries for a specific .og file.

        Enables delta loading: agents check only the changelog to discover
        what changed since their last read.

        Args:
            filepath: The absolute path to the .og file.

        Returns:
            A list of changelog entry dicts.
        """
        og_file = self._files.get(filepath)
        if og_file and og_file.changelog and self._file_is_visible(og_file):
            return [
                e.model_dump()
                for e in og_file.changelog
                if self._changelog_entry_is_visible(og_file, e.target)
            ]
        return []

    def get_node_changelog(self, name: str) -> dict[str, Any] | None:
        """Return a skill node's version + changelog for delta-loading.

        This realizes the ObjectGraph "delta load" idea: instead of re-reading a
        skill's heavy content to find out whether it changed, an agent that loaded
        the skill earlier can check just its current version and changelog entries
        (a few tokens) and decide whether a fresh ``load_skill`` is even warranted.

        Args:
            name: The exact skill node id.

        Returns:
            A dict with ``name``, ``version``, ``updated``, and ``changelog``
            (list of entry dicts), or ``None`` if the node is unknown.
        """
        qid = self._resolve_name(name)
        node = self._nodes.get(qid) if qid else None
        if not node or not self._is_visible(node):
            return None
        filepath = node.source_file
        og_file = self._files.get(filepath)
        meta = og_file.meta.model_dump() if og_file and og_file.meta else {}
        return {
            "name": name,
            "version": meta.get("version", ""),
            "updated": meta.get("updated", ""),
            "changelog": self.get_file_changelog(filepath),
        }

    def get_traverse_hints(self, name: str) -> dict[str, Any] | None:
        """Return the ``::traverse`` hints for a skill node.

        Traverse hints guide how the agent (or the engine) should navigate the
        skill graph when loading this node:

        - ``priority``: ``"high"`` / ``"normal"`` / ``"low"``; controls where
          this node appears in ``search()`` results.
        - ``entry``: preferred starting node when this skill acts as a subgraph
          root (e.g. ``entry: auth`` tells the agent to load ``auth`` first).
        - ``depth``: maximum edge-follow depth (e.g. ``depth: 2``).

        Args:
            name: The exact skill node id.

        Returns:
            A dict with ``name`` + all traverse key/value pairs, or ``None``
            if the node is unknown.  Returns an empty ``traverse`` dict if the
            node exists but has no ``::traverse`` block.
        """
        qid = self._resolve_name(name)
        node = self._nodes.get(qid) if qid else None
        if not node or not self._is_visible(node):
            return None
        return {
            "name": name,
            "traverse": dict(node.traverse or {}),
        }

    @staticmethod
    def _direct_deps(node: OGNode) -> list[str]:
        """Combine a node's ``requires`` field with any ``->[:requires] <id>`` edges.

        Mirrors the dependency extraction in :meth:`resolve_node`'s footer so both
        agree on what a skill directly depends on.
        """
        deps = list(node.requires)
        for edge_line in node.edges:
            if "[:requires]" in edge_line:
                dep_id = edge_line.split("]")[-1].strip()
                if dep_id and dep_id not in deps:
                    deps.append(dep_id)
        return deps

    def _visible_direct_deps(self, node: OGNode) -> list[str]:
        """Return direct dependency names visible to this engine's agent role (BB-365)."""
        visible: list[str] = []
        for dep in self._direct_deps(node):
            dep_qid = self._resolve_name(dep)
            dep_node = self._nodes.get(dep_qid) if dep_qid else None
            if dep_node is not None and not self._is_visible(dep_node):
                continue
            visible.append(dep)
        return visible

    def get_dependency_chain(self, name: str, max_depth: int = 10) -> dict[str, Any] | None:
        """Resolve a skill's transitive ``requires`` dependency chain.

        Realizes ObjectGraph's typed dependency-aware traversal: from a skill node,
        walk its ``requires`` / ``->[:requires]`` edges to discover every prerequisite
        skill the agent should ``load_skill`` before executing, without loading any
        heavy content. Shared dependencies are visited once; back-edges are reported as
        a cycle rather than looping forever.

        Args:
            name: The exact skill node id.
            max_depth: Safety bound on traversal depth.

        Returns:
            ``{name, direct, chain, missing, has_cycle}`` where ``direct`` is the
            immediate dependencies, ``chain`` is the ordered transitive closure
            (excluding the root), ``missing`` are referenced deps not currently
            loaded, and ``has_cycle`` flags a dependency loop. ``None`` if unknown.
        """
        root_qid = self._resolve_name(name)
        root_node = self._nodes.get(root_qid) if root_qid else None
        if root_node is None or not self._is_visible(root_node):
            return None

        direct = self._visible_direct_deps(root_node)
        chain: list[str] = []
        missing: list[str] = []
        visited: set[str] = set()
        has_cycle = False

        def walk(current: str, depth: int, path: frozenset[str]) -> None:
            nonlocal has_cycle
            cur_qid = self._resolve_name(current)
            node = self._nodes.get(cur_qid) if cur_qid else None
            if node is None or not self._is_visible(node) or depth > max_depth:
                return
            for dep in self._visible_direct_deps(node):
                if dep in path:  # back-edge into the current path → cycle
                    has_cycle = True
                    continue
                if dep in visited:  # already resolved on another branch (diamond)
                    continue
                visited.add(dep)
                dep_qid = self._resolve_name(dep)
                dep_node = self._nodes.get(dep_qid) if dep_qid else None
                if dep_node is not None and self._is_visible(dep_node):
                    chain.append(dep)
                    walk(dep, depth + 1, path | {dep})
                elif dep not in missing:
                    missing.append(dep)

        walk(name, 0, frozenset({name}))
        return {
            "name": name,
            "direct": direct,
            "chain": chain,
            "missing": missing,
            "has_cycle": has_cycle,
        }

    def get_skill_graph(self) -> dict[str, Any]:
        """Build the whole-library dependency graph from typed ``requires`` edges.

        Aggregates every loaded node into an adjacency structure with entry-point
        roots (nothing requires them), missing dependencies (referenced but not
        loaded), and any dependency cycles: the data behind ``skill graph`` and
        the Mermaid/DOT visualizations.

        Returns:
            ``{skill_count, edge_count, edges, roots, missing, cyclic, nodes}``
            where ``nodes`` is ``[{name, role, direct, missing, has_cycle}]`` and
            ``edges`` is ``[[from, to], ...]``.
        """
        names = sorted(node.name for node in self.get_all_nodes())
        roles = {node.name: node.role for node in self.get_all_nodes()}
        nodes: list[dict[str, Any]] = []
        edges: list[list[str]] = []
        depended_on: set[str] = set()
        missing: set[str] = set()
        cyclic: list[str] = []

        for name in names:
            chain = self.get_dependency_chain(name) or {}
            direct = list(chain.get("direct", []))
            nodes.append(
                {
                    "name": name,
                    "role": roles.get(name, ""),
                    "direct": direct,
                    "missing": list(chain.get("missing", [])),
                    "has_cycle": bool(chain.get("has_cycle", False)),
                }
            )
            for dep in direct:
                edges.append([name, dep])
                if dep in roles:
                    depended_on.add(dep)
                else:
                    missing.add(dep)
            if chain.get("has_cycle"):
                cyclic.append(name)

        roots = [name for name in names if name not in depended_on]
        return {
            "skill_count": len(names),
            "edge_count": len(edges),
            "edges": edges,
            "roots": roots,
            "missing": sorted(missing),
            "cyclic": cyclic,
            "nodes": nodes,
        }
