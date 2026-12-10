"""ObjectGraph (.og) serializer.

The counterpart to :mod:`hachi.og_engine.parser`. Turns an :class:`OGFile`
(or a single :class:`OGNode`) back into canonical ``.og`` text that the parser
re-reads identically. This is what makes *autonomous skill authoring* possible:
the agent describes a skill it just learned, and the engine persists it as a
real, re-loadable ObjectGraph file rather than a markdown blob.

Round-trip contract: ``parse_og_file(serialize_og_file(f))`` preserves meta,
index, changelog, and every node field the serializer emits.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from hachi.og_engine.parser import OGFile, OGFileMeta, OGIndexEntry, OGNode

if TYPE_CHECKING:
    from collections.abc import Callable, Iterable


def index_entry_for_node(node: OGNode, confidence: float = 1.0) -> OGIndexEntry:
    """Derive the ``::index`` routing row for a node from its own metadata."""
    return OGIndexEntry(
        node_id=node.name,
        node_type=node.role or "skill",
        scope=node.scope or "all",
        confidence=confidence,
        keywords=list(node.keywords),
    )


def _escape_block(text: str) -> str:
    """Neutralize lines that would be misparsed as ObjectGraph markers.

    A content line beginning with ``::`` or ``->[:`` would otherwise be re-read by
    the parser as a new block/edge on reload, corrupting an agent-authored skill
    (a structural-injection risk). A single leading space makes the line ordinary
    content again, because the parser anchors markers at column 0.
    """
    return "\n".join(
        (" " + line) if line.startswith(("::", "->[:")) else line for line in text.split("\n")
    )


def _text_block(marker: str, text: str) -> list[str]:
    """Return a block marker and its escaped text, or nothing for empty text."""
    return [marker, _escape_block(text)] if text else []


def _lines_block(marker: str, lines: Iterable[str]) -> list[str]:
    """Return a block marker and its lines, or nothing when there are no lines."""
    body = list(lines)
    return [marker, *body] if body else []


# Metadata edges (->[:key=value]), in order: the text fields, then the comma lists.
_EDGE_TEXT_FIELDS = ("role", "scope")
_EDGE_LIST_FIELDS = ("keywords", "requires", "requires_auth")

# Content blocks in canonical order. Verbatim blocks are escaped so embedded text that
# looks like an ObjectGraph marker can't inject phantom blocks/edges on reload. (steps
# and reference lines carry an "N. " / "key: " prefix so they're already safe; the
# edges block legitimately starts with "->" so it is left intact.)
_CONTENT_BLOCKS: tuple[Callable[[OGNode], list[str]], ...] = (
    lambda n: _text_block("::dense", n.dense),
    lambda n: _text_block("::warning", n.warning),
    lambda n: _text_block("::summary", n.summary),
    lambda n: _text_block("::full", n.full),
    lambda n: _lines_block("::steps", (f"{i}. {step}" for i, step in enumerate(n.steps, 1))),
    lambda n: _lines_block("::list", (_escape_block(item) for item in n.list_items)),
    lambda n: _text_block("::table", n.table),
    lambda n: [
        line
        for lang, code in n.code_blocks.items()
        for line in (f"::code[lang={lang}]", _escape_block(code))
    ],
    lambda n: _text_block("::example", n.example),
    lambda n: _text_block("::note", n.note),
    lambda n: _lines_block("::reference", (f"{k}: {v}" for k, v in n.reference.items())),
    lambda n: _lines_block("::assertion", (_escape_block(a) for a in n.assertions)),
    lambda n: _lines_block("::edges", n.edges),
)


def render_node(node: OGNode) -> str:
    """Render a single :class:`OGNode` as a ``::node`` block.

    Emits metadata edges first, then content blocks in a stable canonical order.
    Only non-empty fields are written so the output stays compact.
    """
    lines: list[str] = [f"::node[{node.name}]"]

    # Metadata edges (->[:key=value]) must come before any content block.
    lines.extend(
        f"->[:{field}={value}]" for field in _EDGE_TEXT_FIELDS if (value := getattr(node, field))
    )
    lines.extend(
        f"->[:{field}={', '.join(values)}]"
        for field in _EDGE_LIST_FIELDS
        if (values := getattr(node, field))
    )

    for block in _CONTENT_BLOCKS:
        lines.extend(block(node))

    return "\n".join(lines)


# The ::meta fields, in the order they are written.
_META_FIELDS = ("title", "version", "author", "created", "updated", "domain", "scope")


def _meta_block(meta: OGFileMeta) -> str | None:
    """Render the ::meta block, or None when the metadata holds nothing worth writing."""
    if not any(
        (meta.title, meta.version, meta.author, meta.created, meta.domain, meta.scope != "all")
    ):
        return None
    meta_lines = ["::meta"]
    meta_lines.extend(
        f"  {field}: {value}" for field in _META_FIELDS if (value := getattr(meta, field))
    )
    return "\n".join(meta_lines)


def serialize_og_file(og: OGFile) -> str:
    """Render a complete :class:`OGFile` to canonical ``.og`` text."""
    blocks: list[str] = []

    meta_block = _meta_block(og.meta) if og.meta else None
    if meta_block is not None:
        blocks.append(meta_block)

    if og.index:
        index_lines = ["::index", "  # node-id | type | scope | conf | keywords"]
        index_lines.extend(
            f"  {entry.node_id} | {entry.node_type} | {entry.scope} | {entry.confidence} | "
            f"{', '.join(entry.keywords)}"
            for entry in og.index
        )
        blocks.append("\n".join(index_lines))

    if og.changelog:
        log_lines = ["::changelog"]
        log_lines.extend(
            f"  {change.date} | {change.action} | {change.target} | {change.description}"
            for change in og.changelog
        )
        blocks.append("\n".join(log_lines))

    blocks.extend(render_node(node) for node in og.nodes)

    return "\n\n".join(blocks) + "\n"
