"""The three retrieval passes: BM25 search, peek, and resolve."""

import bisect
import math
from collections.abc import Callable
from typing import Any

from hachi.og_engine.engine._base import _EngineBase
from hachi.og_engine.engine._tokens import (
    _MIN_PREFIX_SOURCE_LEN,
    ALL_BLOCKS,
    DEFAULT_LOAD_BLOCKS,
    _tokenize,
    estimate_tokens,
)
from hachi.og_engine.parser import OGNode

# BM25 parameters: term-frequency saturation and document-length normalization.
_BM25_K1 = 1.5
_BM25_B = 0.75

# ::traverse priority ranks. Results tied on score fall back to priority, then to the
# qualified id, so the order never depends on set iteration (BB-187).
_PRIORITY_ORDER = {"high": 0, "normal": 1, "low": 2}

# Pass-2 block costs, in manifest order: (block, the OGNode field that must be set,
# the text whose tokens the block would cost).
_BLOCK_COSTS: tuple[tuple[str, str, Callable[[OGNode], str]], ...] = (
    ("full", "full", lambda n: n.full),
    ("steps", "steps", lambda n: "\n".join(n.steps)),
    ("code", "code_blocks", lambda n: "\n".join(n.code_blocks.values())),
    ("table", "table", lambda n: n.table),
    ("list", "list_items", lambda n: "\n".join(n.list_items)),
    ("example", "example", lambda n: n.example),
    ("assertions", "assertions", lambda n: "\n".join(n.assertions)),
    ("note", "note", lambda n: n.note),
    ("reference", "reference", lambda n: str(n.reference)),
)


def _titled(title: str, text: str) -> list[str]:
    """Return one section with a title line, or nothing for empty text."""
    return [f"\n--- {title} ---\n{text}"] if text else []


def _assertion_sections(node: OGNode) -> list[str]:
    """Return the mandatory-assertions section and the call that checks them."""
    if not node.assertions:
        return []
    return [
        "\n--- MANDATORY ASSERTIONS (run these before proceeding) ---",
        *(f"  - {assertion}" for assertion in node.assertions),
        f'  Call check_skill_assertions(name="{node.name}", params=...) with your '
        "intended parameter values before executing this skill's steps.",
    ]


# Pass-3 renderers by block name; resolve_node renders them in ALL_BLOCKS order.
_RENDERERS: dict[str, Callable[[OGNode], list[str]]] = {
    "warning": lambda n: [f"\n⚠️ WARNING: {n.warning}"] if n.warning else [],
    "dense": lambda n: _titled("Summary (dense)", n.dense),
    "summary": lambda n: _titled("Summary", n.summary),
    "full": lambda n: _titled("Full Details", n.full),
    "steps": lambda n: (
        ["\n--- Steps ---", *(f"  {i}. {step}" for i, step in enumerate(n.steps, 1))]
        if n.steps
        else []
    ),
    "code": lambda n: [f"\n--- Code [{lang}] ---\n{code}" for lang, code in n.code_blocks.items()],
    "table": lambda n: _titled("Data", n.table),
    "list": lambda n: (
        ["\n--- Items ---", *(f"  {item}" for item in n.list_items)] if n.list_items else []
    ),
    "example": lambda n: _titled("Example", n.example),
    "note": lambda n: _titled("Note", n.note),
    "reference": lambda n: _titled(
        "Reference", "\n".join(f"{k}: {v}" for k, v in n.reference.items())
    ),
    "assertions": _assertion_sections,
    "edges": lambda n: (
        ["\n--- Relationships ---", *(f"  {edge}" for edge in n.edges)] if n.edges else []
    ),
}


def _dependency_footer(node: OGNode) -> list[str]:
    """List the node's dependencies by name, so the agent loads them only on demand."""
    deps = list(node.requires)
    for edge_line in node.edges:
        if "[:requires]" in edge_line:
            dep_id = edge_line.split("]")[-1].strip()
            if dep_id and dep_id not in deps:
                deps.append(dep_id)
    if not deps:
        return []
    return [
        f"\n--- Dependencies (call load_skill on these only if needed) ---\n  {', '.join(deps)}"
    ]


class _SearchMixin(_EngineBase):
    """Find skills by query and render them a pass at a time."""

    def _rebuild_sorted_tokens(self) -> None:
        """Rebuild the sorted token list from ``_token_index`` keys.

        Called lazily before a prefix search when new tokens were added since the last
        rebuild. Sorting is O(V log V) but amortized over many queries:
        ``load_directory`` is called once at boot and searches happen repeatedly.
        """
        self._sorted_tokens = sorted(self._token_index.keys())
        self._sorted_tokens_dirty = False

    def _prefix_matched_qids(self, qt: str) -> set[str]:
        """Return all qualified node IDs reachable via prefix-of-``qt`` tokens.

        A token in ``_token_index`` qualifies when it is:
        - at least ``_MIN_PREFIX_SOURCE_LEN`` characters long (distinct from
          the shorter ``_MIN_TOKEN_LEN`` used for exact-match indexing, because a 2-3
          char token is too short a prefix source and over-matches unrelated
          longer words),
        - a proper prefix of ``qt`` (tok != qt, and qt.startswith(tok)).

        Uses a sorted token list + ``bisect`` for O(log V) range entry instead of the
        original O(V) full-scan.  Results are identical to the naïve scan.

        Args:
            qt: A single query token (already lower-cased and stopword-filtered).

        Returns:
            Set of qualified node IDs that match any prefix token.
        """
        if self._sorted_tokens_dirty:
            self._rebuild_sorted_tokens()

        result: set[str] = set()
        tokens = self._sorted_tokens
        if not tokens:
            return result

        # All potential prefix tokens start at or after the minimum prefix of qt.
        # Use qt itself as the upper bound because a prefix must be strictly shorter.
        min_prefix = qt[:_MIN_PREFIX_SOURCE_LEN]
        lo = bisect.bisect_left(tokens, min_prefix)
        for i in range(lo, len(tokens)):
            tok = tokens[i]
            # Once the token sorts past qt, no further token can be a prefix of qt.
            if tok >= qt:
                break
            if len(tok) >= _MIN_PREFIX_SOURCE_LEN and qt.startswith(tok):
                result.update(self._token_index[tok])
        return result

    def search(self, query: str, *, top_k: int | None = None) -> list[dict[str, str]]:
        """Search the skill index by keyword matching against a natural language query.

        Returns a lightweight list of matching node summaries (name + qualified_id + role
        + keywords) so the agent can decide which skill to load in full.

        Args:
            query: A natural language query or keyword string from the agent.
            top_k: Optional maximum number of matches to return. ``None`` returns all
                matches; ``<= 0`` returns an empty list.

        Returns:
            A list of dicts with ``name``, ``qualified_id``, ``role``, ``keywords``, and
            ``source_file`` for each match, ranked by BM25 relevance score descending,
            then by ``::traverse`` priority, then by qualified id.
        """
        self._pass1_count += 1
        if top_k is not None and top_k <= 0:
            return []
        query_tokens = _tokenize(query)
        if not query_tokens or not self._doc_len:
            return []
        avg_dl = sum(self._doc_len.values()) / len(self._doc_len)

        candidate_qids, prefix_qids_per_token = self._candidates(query_tokens)
        scores = {
            qid: score
            for qid in candidate_qids
            if (score := self._bm25_score(qid, query_tokens, prefix_qids_per_token, avg_dl)) > 0
        }

        def _sort_key(qid: str) -> tuple[float, int, str]:
            priority = (self._nodes[qid].traverse or {}).get("priority", "normal")
            return (-scores[qid], _PRIORITY_ORDER.get(priority, 1), qid)

        ranked_qids = sorted(scores, key=_sort_key)
        if top_k is not None:
            ranked_qids = ranked_qids[:top_k]

        return [
            {
                "name": qid if len(self._bare_name_index.get(node.name, [])) > 1 else node.name,
                "qualified_id": qid,
                "role": node.role,
                "keywords": ", ".join(node.keywords),
                "source_file": node.source_file,
            }
            for qid in ranked_qids
            if (node := self._nodes.get(qid)) is not None
        ]

    def _candidates(self, query_tokens: list[str]) -> tuple[set[str], dict[str, set[str]]]:
        """Collect the nodes any query token matches, exactly or through a prefix.

        A prefix match (e.g. "deployment" → "deploy") gives stemming-style recall; it
        uses bisect on ``_sorted_tokens`` for O(log V) lookup instead of an O(V) scan.

        Returns:
            The candidate qualified ids, and each query token's prefix-matched ids, so
            ``_prefix_matched_qids`` runs once per token for both candidates and scores.
        """
        candidate_qids: set[str] = set()
        prefix_qids_per_token: dict[str, set[str]] = {}
        for qt in query_tokens:
            candidate_qids.update(self._token_index.get(qt, []))
            pqids = self._prefix_matched_qids(qt)
            prefix_qids_per_token[qt] = pqids
            candidate_qids.update(pqids)
        return candidate_qids, prefix_qids_per_token

    def _bm25_score(
        self,
        qid: str,
        query_tokens: list[str],
        prefix_qids_per_token: dict[str, set[str]],
        avg_dl: float,
    ) -> float:
        """Score one candidate with BM25 over binary term presence; 0.0 when it is hidden."""
        node = self._nodes.get(qid)
        if node is None or not self._is_visible(node) or not self._is_skill_node(node):
            return 0.0
        n_docs = len(self._doc_len)
        dl = self._doc_len.get(qid, 0)
        score = 0.0
        for qt in query_tokens:
            # The token matches this doc exactly or through a pre-computed prefix match.
            exact = qt in self._token_index and qid in self._token_index[qt]
            if not exact and qid not in prefix_qids_per_token[qt]:
                continue
            tf = 1
            # Use DF of the actual matched token (exact or closest prefix)
            df = self._df.get(qt, len(self._token_index.get(qt, [])))
            df = max(df, 1)
            idf = math.log((n_docs - df + 0.5) / (df + 0.5) + 1.0)
            norm = _BM25_K1 * (1 - _BM25_B + _BM25_B * dl / max(avg_dl, 1))
            score += idf * tf * (_BM25_K1 + 1) / (tf + norm)
        return score

    def get_usage_counters(self) -> dict[str, int]:
        """Return M7 pass-depth counters accumulated since last reset."""
        return {
            "pass1_search": self._pass1_count,
            "pass2_peek": self._pass2_count,
            "pass3_resolve": self._pass3_count,
        }

    def reset_usage_counters(self) -> None:
        """Reset M7 pass-depth counters to zero (call before a benchmark run)."""
        self._pass1_count = 0
        self._pass2_count = 0
        self._pass3_count = 0

    def _ambiguous_name_hint(self, name: str) -> str | None:
        """Suggest only qualified names the caller can see."""
        matches = self._bare_name_index.get(name, [])
        if len(matches) < 2:
            return None
        choices = sorted(
            qid
            for qid in matches
            if (node := self.get_node(qid)) is not None and self._is_skill_node(node)
        )
        if not choices:
            return None
        if len(choices) == 1:
            return f"Use '{choices[0]}' for '{name}'."
        return f"Several skills match '{name}', so use one of these names: {', '.join(choices)}."

    def peek(self, names: list[str]) -> dict[str, Any]:
        """Pass 2: return the compressed view of one or more nodes.

        This is the cheap middle step of the 3-pass model. For each requested
        node it returns only the ``dense`` summary (the ~15-token compression),
        any ``warning`` (warnings always surface), the names of required
        dependencies, and a manifest of which heavy blocks exist and roughly how
        many tokens each would cost in a full load. It deliberately does NOT
        return ``full``/``steps``/``code`` bodies; the agent reads this to
        decide whether a Pass-3 ``load_skill`` is even necessary.

        Args:
            names: One or more node identifiers to peek at.

        Returns:
            A dict mapping each requested name to its compressed view, or to an
            ``{"error": ...}`` entry if the node is unknown.
        """
        self._pass2_count += 1
        result: dict[str, Any] = {}
        for name in names:
            qid = self._resolve_name(name)
            node = self._nodes.get(qid) if qid else None
            if not node or not self._is_visible(node):
                hint = self._ambiguous_name_hint(name)
                result[name] = {"error": hint or f"Skill '{name}' not found."}
                continue

            result[name] = {
                "dense": node.dense or node.summary or "",
                "warning": node.warning,
                "requires": list(node.requires),
                "available_blocks": {
                    block: estimate_tokens(text(node))
                    for block, field, text in _BLOCK_COSTS
                    if getattr(node, field)
                },
                "traverse": node.traverse or {},
            }
        return result

    def resolve_node(self, name: str, blocks: list[str] | None = None) -> str:
        """Pass 3: render a single node's heavy content, optionally a subset.

        Renders only the requested ``blocks`` (or :data:`DEFAULT_LOAD_BLOCKS`
        when none are given). Passing ``["all"]`` expands to :data:`ALL_BLOCKS`.

        This does NOT recursively expand the ``->[:requires]`` dependency tree.
        Dependencies are listed by name in a footer so the agent can choose to
        ``load_skill`` them only if needed. This keeps loading selective instead
        of an all-or-nothing dump.

        Args:
            name: The node identifier.
            blocks: Optional list of block names to render (e.g. ``["steps"]``),
                or ``["all"]`` for everything. Defaults to the execution set.

        Returns:
            A formatted string containing only the requested content.
        """
        self._pass3_count += 1
        qid = self._resolve_name(name)
        node = self._nodes.get(qid) if qid else None
        if not node or not self._is_visible(node):
            if hint := self._ambiguous_name_hint(name):
                return f"Error: {hint}"
            return f"Error: Skill '{name}' not found in the loaded skills."

        selected = list(blocks) if blocks else list(DEFAULT_LOAD_BLOCKS)
        if "all" in selected:
            selected = list(ALL_BLOCKS)
        want = set(selected)

        sections = [f"=== SKILL: {node.name} (role: {node.role}) ==="]
        for block in ALL_BLOCKS:
            if block in want:
                sections.extend(_RENDERERS[block](node))
        sections.extend(_dependency_footer(node))
        return "\n".join(sections)

    def resolve_context(self, name: str) -> str:
        """Pass 3 with default blocks: the behavioral context for a skill node.

        Thin wrapper over :meth:`resolve_node` that renders the execution-default
        block set. Kept for backward compatibility with existing callers.

        Args:
            name: The node identifier.

        Returns:
            A formatted string containing the node's execution-critical content.
        """
        return self.resolve_node(name)
