"""The skill registry every engine mixin shares: loading, lookup, and scope."""

import json
import logging
import threading
from pathlib import Path
from typing import Any

from hachi.core.config import get_hachi_paths
from hachi.core.storage import quarantine_corrupt_file
from hachi.og_engine.engine._tokens import _tokenize
from hachi.og_engine.parser import OGFile, OGNode, parse_og_file

logger = logging.getLogger(__name__)


class _EngineBase:
    """The loaded skill nodes and their indexes, shared by every mixin."""

    def __init__(self, agent_role: str = "*", node_cap: int = 5000) -> None:
        """Initialize the engine.

        Args:
            agent_role: The role of the agent that will query this engine.
                Nodes whose ``scope`` does not match this role (or ``"all"`` /
                ``"public"``) are hidden from all query results.

                Special values:

                - ``"*"`` (the default) bypasses all scope checks, so every node
                  is returned.  Use this for CLI diagnostic tools (``skill
                  show``, ``skill search``, ``doctor``, etc.) where the human
                  user should see the full library.
                - ``"orchestrator"`` sees ``scope=all/public`` AND
                  ``scope=orchestrator`` nodes (brain.og identity + rules).
                  Pass this in :func:`create_agent_session` for the main
                  session engine.
                - Any other value (e.g. ``"analyst"``) sees only
                  ``scope=all/public`` nodes, hiding orchestrator-internal
                  nodes from worker sub-agents.
            node_cap: Maximum number of nodes allowed in a single .og file.
                Files that exceed this cap are rejected loudly (recorded in
                ``failed_files``) to prevent OOM from malicious or corrupt
                skill files.  Default: 5000.
        """
        self._agent_role = agent_role
        # Nodes are keyed by qualified ID: "<file-stem>:<node-name>".
        # Use _resolve_name() to look up by bare name (unambiguous) or qualified ID.
        self._nodes: dict[str, OGNode] = {}  # qualified_id -> OGNode
        self._keyword_index: dict[str, list[str]] = {}  # keyword -> [qualified_id, ...]
        # Bare-name → qualified-ID mapping for unambiguous resolution (migration shim).
        self._bare_name_index: dict[str, list[str]] = {}  # bare_name -> [qualified_id, ...]
        self._files: dict[str, OGFile] = {}  # filepath -> OGFile (file-level metadata + index)
        self._skills_dir: Path | None = None  # root dir; where authored skills are written
        self._skipped_files: list[dict[str, str]] = []  # legacy compat: mirrors _failed_files

        # BM25 retrieval structures (populated by load_file)
        self._token_index: dict[str, list[str]] = {}  # word token → [qualified_id, ...]
        self._df: dict[str, int] = {}  # document frequency: token → number of docs containing it
        self._doc_len: dict[str, int] = {}  # qualified_id → number of indexed tokens
        # Sorted view of _token_index keys for O(log V) prefix search via bisect.
        # Rebuilt lazily after load_file mutates _token_index (see _rebuild_sorted_tokens).
        self._sorted_tokens: list[str] = []
        self._sorted_tokens_dirty: bool = False  # True when _token_index has new keys

        # Phase 4: Persistent usage tracking (platformdirs state_dir)
        _paths = get_hachi_paths()
        self._usage_path = _paths.skill_usage_json
        self._usage: dict[str, dict[str, Any]] = self._load_usage()
        # Usage-write debounce: skip the disk write when a flush already happened
        # within _usage_flush_interval seconds.  The first call after boot (or after
        # the interval expires) always flushes so tests and one-shot runs see the file.
        self._usage_last_flush: float = 0.0  # monotonic time of last successful _save_usage
        self._usage_flush_interval: float = 30.0  # seconds between successive writes
        self._usage_lock: threading.Lock = threading.Lock()

        # UC-SKILL-003: Files that failed to parse are collected here so doctor/lint
        # can surface them as "N files failed to parse" instead of silently dropping them.
        # Each entry is a (Path, reason_str) tuple.
        self._failed_files: list[tuple[Path, str]] = []

        # Hard cap on nodes per file to prevent OOM from malicious .og files.
        # Configurable via the constructor; default is intentionally generous but bounded.
        self._node_cap: int = node_cap

        # Pass-depth counters, incremented on each search/peek/resolve call.
        # Thread-safe via GIL (int increment); reset between benchmark runs.
        self._pass1_count: int = 0  # search() invocations
        self._pass2_count: int = 0  # peek() invocations
        self._pass3_count: int = 0  # resolve_node() invocations

    def _is_visible(self, node: OGNode) -> bool:
        """Return True when this node is accessible to the engine's agent role.

        ``scope="all"`` and ``scope="public"`` are always accessible.
        Any other scope (e.g. ``"orchestrator"``, ``"admin"``) is only
        accessible when ``self._agent_role`` exactly matches it.  The special
        role ``"*"`` bypasses all checks; CLI diagnostic tools use it.
        """
        if self._agent_role == "*":
            return True
        return node.scope in ("all", "public", self._agent_role)

    def _is_skill_node(self, node: OGNode) -> bool:
        """Return True if this node should appear in skill *search* results.

        brain.og nodes are identity/config, not capabilities. Exclude them from
        the skill search surface so ``peek_skill("identity")`` stops rouletting.
        """
        if node.source_file:
            return Path(node.source_file).name.lower() != "brain.og"
        return True

    def _resolve_name(self, name: str) -> str | None:
        """Resolve a node name (bare or qualified) to a qualified ID.

        - ``"file-stem:node-name"`` → direct lookup (qualified).
        - ``"node-name"`` → unambiguous bare-name lookup via ``_bare_name_index``.
          Returns None if the bare name is absent or ambiguous (multiple files).

        Args:
            name: Bare node name or qualified ``stem:name`` identifier.

        Returns:
            The qualified ID string, or None if unresolvable.
        """
        if ":" in name:
            return name if name in self._nodes else None
        matches = self._bare_name_index.get(name, [])
        if len(matches) == 1:
            return matches[0]
        if len(matches) > 1:
            logger.debug(
                "Ambiguous bare name '%s' matches %d nodes (%s); use qualified ID",
                name,
                len(matches),
                ", ".join(matches[:3]),
            )
        return None

    def load_directory(self, skills_dir: Path) -> None:
        """Scan a directory for .og files and index all nodes found within them.

        Args:
            skills_dir: The path to the skills directory (e.g., ~/.hachi/skills/).
        """
        self._skills_dir = skills_dir
        if not skills_dir.exists() or not skills_dir.is_dir():
            return

        for og_file in skills_dir.glob("**/*.og"):
            self.load_file(og_file)

    def load_defaults(self, defaults_dir: Path, *, overrides_dir: Path) -> None:
        """Add the bundled skills that the user's folder does not already provide.

        Setup copies bundled skills into the user's folder, so most nodes exist in
        both. The user's copy wins, which is expected and not a collision. New skills
        still go to the folder from :meth:`load_directory`.

        Args:
            defaults_dir: The bundled skills.
            overrides_dir: The user's folder, already loaded with :meth:`load_directory`.
        """
        for og_file in defaults_dir.glob("**/*.og"):
            self.load_file(og_file, user_copy=overrides_dir / og_file.relative_to(defaults_dir))

    def load_file(
        self,
        filepath: Path,
        *,
        user_copy: Path | None = None,
        replace_existing: bool = False,
    ) -> None:
        """Parse a single .og file and add its nodes and file-level metadata to the index.

        Stores the full OGFile object (with ::meta, ::index, ::schema, ::changelog)
        alongside individual nodes for granular retrieval.

        Security checks:
        - Node-count cap: files exceeding ``_node_cap`` are rejected to prevent OOM.
        - Guard scan: ``::full``, ``::dense``, and ``::summary`` content of each node is
          screened by :func:`hachi.core.security.scan` before indexing. A flagged node
          is quarantined: it stays out of the index, so it is never served to the LLM,
          and is recorded in ``_failed_files``.
        - Parse failures: recorded in ``_failed_files`` so doctor/lint
          can surface them rather than silently dropping the skill.

        Args:
            filepath: Absolute path to the .og file.
            user_copy: Where the user's own copy of a bundled file would be. Nodes
                already loaded from there are kept without reporting a collision.
            replace_existing: When True, remove nodes previously loaded from the
                same filepath before re-indexing so hot-reloads take effect (BB-365).
        """
        og_file = self._parse_for_load(filepath)
        if og_file is None:
            return

        if replace_existing:
            self._unload_file(filepath)

        self._files[str(filepath)] = og_file
        file_stem = filepath.stem
        for node in og_file.nodes:
            qualified_id = f"{file_stem}:{node.name}"
            existing = self._nodes.get(qualified_id)
            if existing and user_copy and existing.source_file == str(user_copy):
                continue
            if not self._rejected_node(filepath, qualified_id, node):
                self._index_node(qualified_id, node)
        self._index_entry_keywords(og_file, file_stem)

        # Mark the sorted-token cache as stale so the next search() rebuilds it.
        self._sorted_tokens_dirty = True

    def _unload_file(self, filepath: Path) -> None:
        """Remove all indexed nodes previously loaded from *filepath* before hot-reload."""
        key = str(filepath)
        self._files.pop(key, None)
        removed_qids = [qid for qid, existing in self._nodes.items() if existing.source_file == key]
        if not removed_qids:
            return
        removed_set = set(removed_qids)
        for qid in removed_qids:
            node = self._nodes.pop(qid)
            bare_list = self._bare_name_index.get(node.name)
            if bare_list is not None:
                remaining = [item for item in bare_list if item != qid]
                if remaining:
                    self._bare_name_index[node.name] = remaining
                else:
                    del self._bare_name_index[node.name]
            self._doc_len.pop(qid, None)
        for kw in list(self._keyword_index):
            kept = [qid for qid in self._keyword_index[kw] if qid not in removed_set]
            if kept:
                self._keyword_index[kw] = kept
            else:
                del self._keyword_index[kw]
        for tok in list(self._token_index):
            before = self._token_index[tok]
            removed_docs = {qid for qid in before if qid in removed_set}
            if not removed_docs:
                continue
            kept = [qid for qid in before if qid not in removed_set]
            if kept:
                self._token_index[tok] = kept
                self._df[tok] = max(0, self._df.get(tok, 0) - len(removed_docs))
            else:
                del self._token_index[tok]
                self._df.pop(tok, None)
        self._sorted_tokens_dirty = True

    def _record_failure(self, path: Path, reason: str) -> None:
        """Add to both the new typed list and the legacy dict list."""
        self._failed_files.append((path, reason))
        self._skipped_files.append({"file": str(path), "error": reason})

    def _parse_for_load(self, filepath: Path) -> OGFile | None:
        """Parse a file to load, or record why it can't be loaded and return None."""
        try:
            og_file = parse_og_file(str(filepath))
        except Exception as e:  # noqa: BLE001 - one bad skill file must not stop the rest loading
            # Record the parse failure in _failed_files as well as logging it, so
            # it doesn't vanish silently.
            reason = str(e)
            logger.warning("Failed to parse %s: %s", filepath, reason)
            self._record_failure(filepath, reason)
            return None

        # Reject files whose node count exceeds the configured cap.
        if len(og_file.nodes) > self._node_cap:
            reason = (
                f"node count {len(og_file.nodes)} exceeds cap {self._node_cap}; "
                "file rejected to prevent resource exhaustion"
            )
            logger.error("Skill file rejected: %s: %s", filepath, reason)
            self._record_failure(filepath, reason)
            return None
        return og_file

    def _rejected_node(self, filepath: Path, qualified_id: str, node: OGNode) -> bool:
        """Return True, after logging and recording why, when a node must not be indexed."""
        # Hard collision guard: same stem+name from two different files means
        # the library has an unresolvable ambiguity, so log an error.
        if qualified_id in self._nodes:
            existing = self._nodes[qualified_id]
            logger.error(
                "Node ID collision: '%s' already loaded from '%s'; "
                "ignoring duplicate from '%s'. Rename one of the nodes.",
                qualified_id,
                existing.source_file,
                filepath,
            )
            self._record_failure(
                filepath,
                f"collision: '{qualified_id}' already loaded from '{existing.source_file}'",
            )
            return True

        # Deferred import keeps startup fast and avoids circular deps.
        from hachi.core.security import scan as _guard_scan

        # Screen ::full and ::dense content before indexing.
        # ::code and ::assertion blocks are deliberately NOT evaluated here;
        # they remain inert text. Only the prose blocks that reach the LLM
        # context window need scanning.
        combined_prose = "\n".join(filter(None, [node.full, node.dense, node.summary]))
        if not combined_prose:
            return False
        is_safe, threat_id = _guard_scan(combined_prose)
        if is_safe:
            return False
        logger.warning(
            "Skill node '%s' in '%s' flagged by guard scan (%s); "
            "node quarantined and will not be served to the LLM.",
            node.name,
            filepath,
            threat_id,
        )
        self._record_failure(
            filepath,
            f"node '{node.name}' quarantined: guard scan flagged '{threat_id}'",
        )
        return True

    def _index_node(self, qualified_id: str, node: OGNode) -> None:
        """Add a node to the name, keyword, and BM25 indexes."""
        self._nodes[qualified_id] = node

        # Bare-name index for unambiguous backward-compat resolution
        if node.name not in self._bare_name_index:
            self._bare_name_index[node.name] = []
        self._bare_name_index[node.name].append(qualified_id)

        # Index every keyword → qualified ID for fast lookup
        for kw in node.keywords:
            kw_lower = kw.lower()
            if kw_lower not in self._keyword_index:
                self._keyword_index[kw_lower] = []
            if qualified_id not in self._keyword_index[kw_lower]:
                self._keyword_index[kw_lower].append(qualified_id)

        # BM25 token index: tokenize name + keywords, track DF and doc length
        bm25_text = node.name.replace("_", " ") + " " + " ".join(node.keywords)
        tokens = _tokenize(bm25_text)
        self._doc_len[qualified_id] = len(tokens)
        unique_tokens_this_doc: set[str] = set()
        for tok in tokens:
            self._token_index.setdefault(tok, []).append(qualified_id)
            if tok not in unique_tokens_this_doc:
                self._df[tok] = self._df.get(tok, 0) + 1
                unique_tokens_this_doc.add(tok)

    def _index_entry_keywords(self, og_file: OGFile, file_stem: str) -> None:
        """Index the keywords of a file's ::index entries for file-level routing."""
        for entry in og_file.index:
            # Index entries may reference bare names; qualify them if possible
            entry_qid = f"{file_stem}:{entry.node_id}"
            for kw in entry.keywords:
                kw_lower = kw.lower()
                if kw_lower not in self._keyword_index:
                    self._keyword_index[kw_lower] = []
                if entry_qid not in self._keyword_index[kw_lower]:
                    self._keyword_index[kw_lower].append(entry_qid)
                # Augment BM25 token index with ::index keywords so nodes that
                # declare keywords only in ::index (e.g. brain.og) are reachable.
                if entry_qid in self._nodes:
                    for tok in _tokenize(kw_lower):
                        existing_toks = self._token_index.get(tok, [])
                        if entry_qid not in existing_toks:
                            self._token_index.setdefault(tok, []).append(entry_qid)
                            self._df[tok] = self._df.get(tok, 0) + 1
                            self._doc_len[entry_qid] = self._doc_len.get(entry_qid, 0) + 1

    @property
    def failed_files(self) -> list[tuple[Path, str]]:
        """Return the list of files that failed to load, as (path, reason) tuples.

        UC-SKILL-003: Parse failures and security quarantines are no longer silently
        discarded. Callers (``doctor``, ``skill list``, CLI diagnostics) should inspect
        this list to report "N files failed to parse" with the reason for each.

        Returns:
            A list of ``(Path, reason_string)`` tuples in load order.
        """
        return list(self._failed_files)

    def get_parse_failures(self) -> list[dict[str, str]]:
        """Return parse/quarantine failures as serialisable dicts for CLI/doctor use.

        Returns:
            A list of ``{"file": str, "reason": str}`` dicts.
        """
        return [{"file": str(p), "reason": r} for p, r in self._failed_files]

    def list_all_skills(self) -> list[dict[str, str]]:
        """Return a summary of every loaded skill node visible to this engine's role.

        Nodes whose scope does not match the engine's ``agent_role`` are silently
        omitted, so the caller only sees skills it is allowed to use.

        Returns:
            A list of dicts with 'name', 'role', and 'keywords' for each
            accessible loaded node.
        """
        results = []
        for node in self._nodes.values():
            if not self._is_visible(node):
                continue
            results.append(
                {
                    "name": node.name,
                    "role": node.role,
                    "keywords": ", ".join(node.keywords),
                }
            )
        return results

    def get_node(self, name: str) -> OGNode | None:
        """Retrieve the full OGNode by its exact name.

        Nodes outside the engine's agent role scope are treated as if they
        do not exist (returns ``None``), so RBAC enforcement is consistent
        whether a caller uses the tool path or the direct accessor.

        Args:
            name: The node identifier (e.g., 'deploy_to_prod').

        Returns:
            The full OGNode or None if not found or not accessible.
        """
        qid = self._resolve_name(name)
        if qid is None:
            return None
        node = self._nodes.get(qid)
        if node is None or not self._is_visible(node):
            return None
        return node

    def get_all_nodes(self) -> list[OGNode]:
        """Return all indexed skill nodes visible to this engine's agent role."""
        return [n for n in self._nodes.values() if self._is_visible(n)]

    def get_nodes_by_role(self, role: str) -> list[OGNode]:
        """Return the nodes with a given role that the engine's agent role can see.

        Used by the IntegrationRuntime to find 'env' and 'integration'
        nodes; also used by the doctor command to count MCP server declarations.

        Args:
            role: The role to filter by (e.g., 'env', 'integration', 'skill').

        Returns:
            A list of OGNode objects matching the given role.
        """
        return [n for n in self._nodes.values() if n.role == role and self._is_visible(n)]

    @property
    def node_count(self) -> int:
        """Return the number of indexed skill nodes visible to this engine's role."""
        if self._agent_role == "*":
            return len(self._nodes)
        return sum(1 for n in self._nodes.values() if self._is_visible(n))

    def _load_usage(self) -> dict[str, dict[str, Any]]:
        """Load the usage database from disk. Returns empty dict on error."""
        try:
            if self._usage_path.exists():
                raw = json.loads(self._usage_path.read_text(encoding="utf-8"))
                if not isinstance(raw, dict):
                    raise ValueError("skill usage DB must be a JSON object")
                return raw
        except (OSError, ValueError, RecursionError):
            # An unreadable file, or JSON that is invalid or too deeply nested.
            # BB-51: quarantine the unparseable file BEFORE returning the empty
            # default, so the next _save_usage() can't silently clobber it.
            logger.warning("Failed to load skill usage DB, starting fresh")
            quarantine_corrupt_file(self._usage_path)
        return {}
