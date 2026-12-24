"""MemoryWriter: the write side of memory, which serializes typed nodes to memory/*.og files.

Nodes are written in the OG format that MemoryIndex can immediately
index, so the read path (semantic_search via RRF) sees new facts on the next
turn without any conversion step.

File routing by node role:
  preference  → profile.og
  rule        → agent.og         (behavioral corrections the user gave the agent)
  fact        → projects/<slug>.og  (workspace/technical facts, or core_memory.og fallback)
  event       → journal/<session-id>.og
  episode     → journal/<session-id>.og   (a digest of the whole session)
  task        → projects/<slug>.og  (tasks are project-scoped)
  person      → people/<name-slug>.og
"""

from __future__ import annotations

import hashlib
import logging
import re
import threading
import time
import unicodedata
from contextlib import contextmanager
from dataclasses import dataclass, field, replace
from functools import partial
from itertools import chain, count
from pathlib import Path
from typing import TYPE_CHECKING, Any

from hachi.core.memory._fact_sources import (
    is_source_edge,
    read_facts_of,
    with_source,
    without_fact,
    without_message,
    without_sessions,
)
from hachi.core.memory._validity import has_ended, read_node_edges
from hachi.core.security import scan as guard_scan
from hachi.core.storage import atomic_write_text, file_lock

if TYPE_CHECKING:
    from collections.abc import Callable, Collection, Iterator

    from hachi.core.memory._fact_sources import FactHistory, FactSource
    from hachi.core.memory._records import MemoryRecords

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Data model
# ---------------------------------------------------------------------------


@dataclass(slots=True)
class MemoryNode:
    """A typed memory node ready to be written to an .og file."""

    name: str
    role: str  # fact | preference | event | episode | rule | task | person
    dense: str
    keywords: list[str] = field(default_factory=list)
    session_id: str = ""
    project_slug: str = ""
    person_slug: str = ""
    # Typed edge declarations (written as ->[:key=value] lines in the .og block)
    edges: list[str] = field(default_factory=list)
    # Optional status field used by task nodes ("open" | "done" | "blocked")
    status: str = ""
    # When the node was saved, as an ISO 8601 time; empty means now.
    updated: str = ""
    # The name of the older node that this one replaces.
    supersedes: str = ""
    # Whether it matters in most conversations, such as where the user lives.
    always: bool = False
    # The user's message that it comes from, if it's known.
    source: FactSource | None = None


# ---------------------------------------------------------------------------
# OG serialization helpers
# ---------------------------------------------------------------------------


def _slugify(text: str, max_len: int = 48) -> str:
    """Convert text in any script into a safe OG node-name / file-stem slug (BB-396)."""
    lowered = unicodedata.normalize("NFC", text.lower().strip())
    slug = "".join(c if c in "_-" or unicodedata.category(c)[0] in "LMN" else "-" for c in lowered)
    slug = re.sub(r"-+", "-", slug).strip("-")
    return slug[:max_len] or "node"


def _ts() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


def _one_line(text: str) -> str:
    """Join text onto one line, so an edge value can't end its line early (BB-142)."""
    return " ".join(text.split())


def _inert(text: str) -> str:
    """Indent each line that ``.og`` syntax would read as a node, edge, or block (BB-142).

    The parser reads ``::`` and ``->`` only at the start of a line, and it strips the
    indent from the first line of a block, so the saved text reads back unchanged
    apart from the indents.
    """
    return "\n".join(
        f" {line}" if line.startswith(("::", "->")) else line for line in text.split("\n")
    )


def _node_block(node: MemoryNode, session_id: str = "") -> str:
    """Render a single OG ``::node`` block for the given node."""
    kw = _one_line(", ".join(node.keywords)) if node.keywords else node.role
    lines: list[str] = [
        f"::node[{node.name}]",
        f"->[:role={node.role}]",
        f"->[:keywords={kw}]",
    ]
    if session_id or node.session_id:
        lines.append(f"->[:evidence=session:{node.session_id or session_id}]")
    if node.source:
        lines.append(node.source.as_edge())
    if node.status:
        lines.append(f"->[:status={node.status}]")
    if node.always:
        lines.append("->[:always=true]")
    if node.supersedes:
        lines.append(f"->[:supersedes={_one_line(node.supersedes)}]")
    # Write typed edge declarations.
    for edge in node.edges:
        # Normalize: ensure ->[:key=value] format
        e = _one_line(edge)
        if e and not e.startswith("->"):
            e = f"->[:about={e}]"
        if e and not is_source_edge(e):
            lines.append(e)
    lines += [
        f"->[:updated={_one_line(node.updated) or _ts()}]",
        "::dense",
        _inert(node.dense),
        "",
    ]
    return "\n".join(lines)


# ---------------------------------------------------------------------------
# File routing
# ---------------------------------------------------------------------------


def _route(node: MemoryNode, memory_dir: Path) -> Path:
    """Return the .og file path for this node."""
    role = node.role
    if role == "preference":
        return memory_dir / "profile.og"
    if role == "rule":
        return memory_dir / "agent.og"
    if role == "person":
        slug = node.person_slug or _slugify(node.dense.split()[0] if node.dense else "person")
        return memory_dir / "people" / f"{slug}.og"
    if role in ("event", "episode"):
        session = node.session_id or "unknown"
        return memory_dir / "journal" / f"{session}.og"
    # fact / task → projects/<slug> or core fallback
    if node.project_slug:
        return memory_dir / "projects" / f"{node.project_slug}.og"
    return memory_dir / "core_memory.og"


# ---------------------------------------------------------------------------
# Writer
# ---------------------------------------------------------------------------


def fact_name(content: str) -> str:
    """Return the name of the node that holds a fact, which comes from its text."""
    return "fact-" + hashlib.sha256(content.encode()).hexdigest()[:12]


class MemoryWriter:
    """Appends typed MemoryNode objects to the correct memory/*.og files.

    Each call to write_nodes():
    1. Drops the nodes the memory guard flags, keeping them in ``records`` if given.
    2. Groups nodes by their target file.
    3. Reads existing node IDs from each file to avoid duplicates.
    4. Appends new nodes only.
    5. Optionally triggers an index refresh on the attached MemoryIndex.
    """

    def __init__(
        self, memory_dir: Path, graph_index: Any = None, records: MemoryRecords | None = None
    ) -> None:
        """Create the writer.

        Args:
            memory_dir: The folder that holds the memory files.
            graph_index: The keyword index to refresh after each write, if any.
            records: The store that keeps the nodes the memory guard flags, if any.
        """
        self._memory_dir = memory_dir
        self._graph_index = graph_index  # optional MemoryIndex; refreshed after writes
        self._records = records
        # The message that everything written comes from. Only a job's own writer has one.
        self.source: FactSource | None = None
        self._lock = threading.RLock()
        self._holds_files = False

    def write_fact(self, content: str, category: str = "workspace_state") -> str:
        """Convenience: write a single unstructured fact as a ``fact`` node.

        Used by ``FTS5MemoryProvider.upsert()`` to persist raw facts to .og files.

        Args:
            content:  The fact text to persist.
            category: Organisational tag (written as a keyword).

        Returns:
            The node name (content-addressed slug).
        """
        node_name = fact_name(content)
        node = MemoryNode(
            name=node_name,
            role="fact",
            # The whole fact (BB-151).
            dense=content,
            keywords=[category],
        )
        self.write_nodes([node])
        return node_name

    def forget_fact(self, node_id: str) -> FactHistory | None:
        """Remove a fact with its older versions, and return what they said and came from.

        Args:
            node_id: The fact's id in the index, such as ``profile:pref-1a2b3c``.

        Returns:
            What was removed, or None if there is no such fact.
        """
        path, name = self._find_node(node_id, by_name=True)
        if path is None:
            return None
        with self._changing_files():
            text, forgotten = without_fact(_read_file(path), name)
            if forgotten is not None:
                _save_rest(path, text)
                if self._graph_index is not None:
                    self._graph_index.refresh()
        return forgotten

    def read_fact(self, node_id: str) -> FactHistory | None:
        """Return what :meth:`forget_fact` would remove, or None if there is no such fact."""
        path, name = self._find_node(node_id, by_name=True)
        return None if path is None else without_fact(_read_file(path), name)[1]

    def forget_sessions(self, session_ids: Collection[str], *, with_facts: bool) -> int:
        """Remove the digests of conversations.

        Args:
            session_ids: The conversations, by their ids in ``sessions.db``.
            with_facts: Also remove the facts that only these conversations taught.

        Returns:
            How many facts were removed.
        """
        return self._rewrite(
            partial(without_sessions, session_ids=session_ids, with_facts=with_facts)
        )

    def read_facts_of(
        self, session_ids: Collection[str], *, with_ended: bool = False
    ) -> dict[str, str]:
        """Return the facts that only some conversations taught, by id, without replaced ones."""
        return {
            f"{path.relative_to(self._memory_dir).with_suffix('').as_posix()}:{name}": text
            for path in sorted(self._memory_dir.rglob("*.og"))
            for name, text in read_facts_of(
                _read_file(path), session_ids, with_ended=with_ended
            ).items()
        }

    def forget_message(self, message: FactSource) -> None:
        """Remove the facts that only one message taught."""
        self._rewrite(lambda text: (without_message(text, message), []))

    def _rewrite(self, change: Callable[[str], tuple[str, list[str]]]) -> int:
        """Apply *change* to every memory file, and count the names it returns."""
        count = 0
        is_changed = False
        with self._changing_files():
            for path in sorted(self._memory_dir.rglob("*.og")):
                before = _read_file(path)
                text, removed = change(before)
                count += len(removed)
                if text != before:
                    is_changed = True
                    _save_rest(path, text)
            if is_changed and self._graph_index is not None:
                self._graph_index.refresh()
        return count

    def add_source(self, node_id: str, source: FactSource) -> bool:
        """Name a message that a saved fact comes from, and return whether that was new."""
        return self._edit_node(node_id, partial(with_source, source=source))

    def close_node(self, node_id: str, valid_until: str) -> bool:
        """Keep a fact in its file as history, because it stopped being true.

        Args:
            node_id: The fact's id in the index, such as ``profile:pref-1a2b3c``.
            valid_until: When it stopped, as an ISO 8601 time.

        Returns:
            Whether the fact was found and changed.
        """
        return self._edit_node(node_id, partial(_with_edge, key="valid_until", value=valid_until))

    def confirm_node(self, node_id: str, said_at: str) -> bool:
        """Give a fact the time when the user said it again.

        Args:
            node_id: The fact's id in the index.
            said_at: When the user said it, as an ISO 8601 time.

        Returns:
            Whether the fact was found and changed.
        """
        return self._edit_node(node_id, partial(_with_edge, key="updated", value=said_at))

    def replace_node(self, node_id: str, node: MemoryNode, valid_until: str) -> bool:
        """Write the fact that is true now, and then close the one that it replaces.

        A crash in between leaves both facts, never neither.

        Args:
            node_id: The old fact's id in the index.
            node: The new fact.
            valid_until: When the old fact stopped being true, as an ISO 8601 time.

        Returns:
            Whether the new fact replaced the old one. False when there is no such old
            fact or the memory guard refused the new one, and then nothing changed.
        """
        with self._changing_files():
            path, name = self._find_node(node_id)
            if path is None or name not in _read_node_ids(path):
                return False
            if not self.write_nodes([replace(node, supersedes=name)]):
                return False
            return self.close_node(node_id, valid_until)

    @contextmanager
    def _changing_files(self) -> Iterator[None]:
        """Keep every other thread and process from changing the files during one change.

        The lock file is beside the memory folder, not in it, because people sync the folder.
        """
        with self._lock:
            if self._holds_files:
                yield  # A change that is part of another one.
                return
            with file_lock(self._memory_dir):
                self._holds_files = True
                try:
                    yield
                finally:
                    self._holds_files = False

    def _find_node(self, node_id: str, *, by_name: bool = False) -> tuple[Path | None, str]:
        """Return the memory file that an id names, or None, and the node's name."""
        relative, _, name = node_id.rpartition(":")
        if by_name and not relative:  # As the recalled context names it (BB-836).
            files = [p for p in self._memory_dir.rglob("*.og") if name in _read_node_ids(p)]
            return (files[0] if len(files) == 1 else None), name
        path = (self._memory_dir / f"{relative}.og").resolve()
        is_ours = path.is_relative_to(self._memory_dir.resolve()) and path.is_file()
        return (path if relative and name and is_ours else None), name

    def _edit_node(self, node_id: str, change: Callable[[str, str], str]) -> bool:
        """Apply *change* to the text of a node's file, given the text and the node's name."""
        path, name = self._find_node(node_id)
        if path is None:
            return False
        with self._changing_files():
            text = _read_file(path)
            changed = change(text, name)
            if changed == text:
                return False
            _write_file(path, changed)
            if self._graph_index is not None:
                self._graph_index.refresh()
            return True

    def write_nodes(
        self,
        nodes: list[MemoryNode],
        session_id: str = "",
        by_agent: str = "",
    ) -> int:
        """Write nodes to their respective .og files. Returns the count written.

        Args:
            nodes:      Nodes to persist.
            session_id: Session ID stamped on ``evidence=session:<id>`` edges.
            by_agent:   Provenance. When non-empty, appends a
                        ``->[:by=agent:<by_agent>]`` edge to every node so
                        the memory gardener can trace which sub-agent wrote it.
        """
        nodes = [
            replace(node, source=node.source or self.source)
            for node in nodes
            if self._passes_guard(node)
        ]
        if not nodes:
            return 0

        # Inject the provenance edge into each node before routing.
        if by_agent:
            provenance_edge = f"->[:by=agent:{by_agent}]"
            nodes = [replace(n, edges=[*n.edges, provenance_edge]) for n in nodes]

        # Group by target file
        by_file: dict[Path, list[MemoryNode]] = {}
        for node in nodes:
            target = _route(node, self._memory_dir)
            by_file.setdefault(target, []).append(node)

        written = 0
        with self._changing_files():
            for target_path, file_nodes in by_file.items():
                target_path.parent.mkdir(parents=True, exist_ok=True)
                existing_ids = _read_node_ids(target_path)

                new_blocks: list[str] = []
                for node in _keep_history(target_path, file_nodes):
                    if node.name in existing_ids:
                        # Update dense content of existing node by rewriting the block
                        _update_dense(target_path, node)
                        written += 1
                    else:
                        new_blocks.append(_node_block(node, session_id))
                        written += 1

                if new_blocks:
                    _append_blocks(target_path, new_blocks)

            if written and self._graph_index is not None:
                try:
                    self._graph_index.refresh()
                except Exception:
                    logger.debug("MemoryWriter: index refresh failed after write", exc_info=True)

        logger.debug("MemoryWriter: wrote %d nodes to %d files", written, len(by_file))
        return written

    def _passes_guard(self, node: MemoryNode) -> bool:
        """Return whether the memory guard passes a node's text, keeping it if not (BB-148)."""
        is_safe, threat_id = guard_scan(node.dense)
        if is_safe:
            return True
        threat = threat_id or "unknown"
        logger.warning("MemoryGuard blocked node %s: threat=%s", node.name, threat)
        if self._records is not None:
            self._records.quarantine(node.dense, node.role, threat)
        return False

    def write_episode(
        self, session_id: str, summary: str, keywords: list[str] | None = None
    ) -> None:
        """Write a session-close episode node to journal/<session_id>.og."""
        node = MemoryNode(
            name=f"episode-{session_id}",
            role="episode",
            dense=summary,
            keywords=keywords if keywords else ["session", "episode"],
            session_id=session_id,
        )
        self.write_nodes([node], session_id=session_id)


# ---------------------------------------------------------------------------
# Low-level file helpers
# ---------------------------------------------------------------------------

_NODE_ID_RE = re.compile(r"^::node\[([^\]]+)\]", re.MULTILINE)
# Keeps bytes that aren't UTF-8 as they are when a file is read, changed, and written.
_KEEP_BAD_BYTES = "surrogateescape"


def _read_file(path: Path) -> str:
    """Return a memory file's text without a byte order mark, or nothing when there is no file."""
    return path.read_text(encoding="utf-8-sig", errors=_KEEP_BAD_BYTES) if path.exists() else ""


def _write_file(path: Path, text: str) -> None:
    """Replace a memory file with text that :func:`_read_file` returned, changed or not."""
    atomic_write_text(path, text, errors=_KEEP_BAD_BYTES)


def _save_rest(path: Path, text: str) -> None:
    """Save what is left of a file. One named after what it is about goes with its last node."""
    if path.parent.name in {"journal", "people", "projects"} and not _NODE_ID_RE.search(text):
        path.unlink()
    else:
        _write_file(path, text)


def _find_block(text: str, name: str) -> tuple[int, int] | None:
    """Return where the block of the node called *name* starts and ends in a file's text."""
    header = re.search(rf"^::node\[{re.escape(name)}\][^\n]*\n", text, re.MULTILINE)
    if header is None:
        return None
    following = re.compile(r"^::node\[", re.MULTILINE).search(text, header.end())
    return header.start(), following.start() if following else len(text)


def _without_node(text: str, name: str) -> str:
    """Return the file text without the block of the node called *name*."""
    found = _find_block(text, name)
    return text if found is None else text[: found[0]] + text[found[1] :]


def _with_edge(text: str, name: str, *, key: str, value: str) -> str:
    """Return the file text with one edge of the node called *name* set to *value*."""
    found = _find_block(text, name)
    if found is None:
        return text
    start, end = found
    lines = text[start:end].split("\n")
    # The edges come before the node's first text block.
    edges = next((n for n, line in enumerate(lines) if n and line.startswith("::")), len(lines))
    kept = [line for line in lines[:edges] if not line.startswith(f"->[:{key}=")]
    kept.append(f"->[:{key}={_one_line(value)}]")
    return text[:start] + "\n".join(kept + lines[edges:]) + text[end:]


def _keep_history(path: Path, nodes: list[MemoryNode]) -> list[MemoryNode]:
    """Rename each new node that would overwrite a fact that is history in its file."""
    taken, ended = _read_node_ids(path), _read_ended_ids(path)
    return [
        replace(node, name=_free_name(node.name, {*taken, node.supersedes}))
        if node.supersedes or node.name in ended
        else node
        for node in nodes
    ]


def _free_name(name: str, taken: set[str]) -> str:
    """Return *name*, or the name with the first number that none of *taken* has."""
    numbered = (f"{name}-{n}" for n in count(2))
    return next(free for free in chain([name], numbered) if free not in taken)


def _read_ended_ids(path: Path) -> set[str]:
    """Return the names of the nodes in a file that are no longer true."""
    nodes = read_node_edges(_read_file(path))
    return {name for name, edges in nodes.items() if has_ended(edges.get("valid_until", ""))}


def _read_node_ids(path: Path) -> set[str]:
    """Return the set of node names already present in an .og file."""
    return {m.group(1) for m in _NODE_ID_RE.finditer(_read_file(path))}


def _append_blocks(path: Path, blocks: list[str]) -> None:
    """Append new OG node blocks to the file, creating it with a ::meta header if new."""
    if not path.exists():
        header = f"::meta\n  title: {path.stem.replace('-', ' ').title()}\n  version: 1.0.0\n\n"
    else:
        header = ""
    existing = _read_file(path)
    separator = "\n" if existing and not existing.endswith("\n\n") else ""
    _write_file(path, existing + separator + header + "\n".join(blocks))


def _update_dense(path: Path, node: MemoryNode) -> None:
    """Replace the whole ``::dense`` text of an existing node in place, and its time (BB-143)."""
    text = _read_file(path)

    # The text runs to the next block or node marker, or to the end of the file.
    pattern = re.compile(
        rf"(::node\[{re.escape(node.name)}\][^\n]*(?:\n(?!::node)[^\n]*)*\n::dense\n)"
        r"(.*?)(?=\n::|\Z)",
        re.DOTALL,
    )
    dense = _inert(node.dense)
    new_text = pattern.sub(lambda m: m.group(1) + dense + "\n", text, count=1)
    new_text = _with_edge(new_text, node.name, key="updated", value=node.updated or _ts())
    if node.always:
        new_text = _with_edge(new_text, node.name, key="always", value="true")
    if node.source:
        new_text = with_source(new_text, node.name, node.source)
    if new_text != text:
        _write_file(path, new_text)
