"""The ObjectGraph (.og) file parser.

This module is the lexical parser for the ObjectGraph file format. It converts raw `.og` text
into structured Python objects (OGFile, OGNode) that the engine can index and the agent can consume.

Architecture:
    OGFile (file-level container)
    ├── meta       : File metadata (title, version, author, domain, scope)
    ├── index      : Query routing table (the agent's navigation map)
    ├── schema     : Domain type definitions
    ├── changelog  : Delta loading entries for diff-aware reads
    └── nodes[]    : List of OGNode objects (the actual content)

The .og format implements the 3-Pass Reading Model:
    Pass 1: Read ::index (~30 tokens). The agent learns what exists.
    Pass 2: Read ::dense blocks (~10 tokens/node). The agent gets compressed context.
    Pass 3: Read ::full blocks (complete content). The agent gets execution details.

File-Level Tags (parsed from preamble, before any ::node):
    - ::meta       : File metadata (title, version, domain, scope, checksum)
    - ::index      : Query routing table for O(1) node lookup
    - ::schema     : Domain type definitions (node-types, edge-types, scope-levels)
    - ::changelog  : Structured diff entries for delta loading

Node-Level Tags (parsed within each ::node block):
    - ::dense      : Compressed keyword summary (Pass 2)
    - ::full       : Complete human-readable prose (Pass 3)
    - ::code[lang] : Executable code blocks with language tag
    - ::steps      : Ordered sequential instructions
    - ::list       : Unordered enumerable items
    - ::table      : Structured data (never summarized)
    - ::warning    : Critical callout (always read)
    - ::note       : Informational aside (optional)
    - ::example    : Concrete illustration (skippable if known)
    - ::reference  : External link or citation
    - ::summary    : Pre-written human summary
    - ::assertion  : Executable validation condition
    - ::edges      : Typed relationship declarations
    - ::traverse   : Traversal hints (entry, depth-limit, priority)
    - ::config     : Key-value configuration block
    - ::tool       : Tool definition block for LLM registration
    - ::api[name]  : API definition block for Universal REST Adapter
"""

import re
from pathlib import Path

from hachi.og_engine.parser._blocks import (
    _parse_changelog,
    _parse_index,
    _parse_meta,
    _parse_schema,
)
from hachi.og_engine.parser._models import (
    OGChangelogEntry,
    OGFile,
    OGFileMeta,
    OGIndexEntry,
    OGNode,
)
from hachi.og_engine.parser._node import _parse_node_body

# Maximum number of ::node blocks allowed in a single .og file when parsed
# standalone. The engine enforces its own configurable cap in load_file; this parser-level
# guard is a defense-in-depth fallback that bounds memory even if the engine
# cap is bypassed by a direct parse_og_file() call.
_PARSER_NODE_CAP: int = 10_000

NODE_PATTERN = re.compile(r"^::node\[(.+?)\]", re.MULTILINE)


def parse_og_file(filepath: str) -> OGFile:
    """Parse a single .og file into a fully structured OGFile object.

    This is the main entry point for the parser. It handles both file-level
    tags (::meta, ::index, ::schema, ::changelog) from the preamble and
    node-level tags from each ::node block.

    Args:
        filepath: The absolute path to the .og file.

    Returns:
        An OGFile object containing all parsed metadata, index, and nodes.
    """
    return parse_og_text(Path(filepath).read_text(encoding="utf-8"), filepath)


def parse_og_text(raw_text: str, filepath: str) -> OGFile:
    """Parse the text of an .og file, for a caller that has already read it.

    Args:
        raw_text: The file's text.
        filepath: The file that the nodes name as their source.

    Returns:
        An OGFile object containing all parsed metadata, index, and nodes.

    Raises:
        ValueError: If the text holds more nodes than the parser accepts.
    """
    # Split the file into individual node sections
    node_splits = NODE_PATTERN.split(raw_text)

    # node_splits[0] is the preamble (everything before the first ::node)
    # This is where ::meta, ::index, ::schema, ::changelog live.
    # After that, it alternates: [name, body, name, body, ...]
    preamble = node_splits[0] if node_splits else ""

    # Parse file-level tags from the preamble
    og_file = OGFile(source_file=filepath)
    og_file.meta = _parse_meta(preamble)
    og_file.index = _parse_index(preamble)
    og_file.og_schema = _parse_schema(preamble)
    og_file.changelog = _parse_changelog(preamble)

    # Pre-check the node count using the split result to fail fast
    # without allocating node objects for millions of entries.
    raw_node_count = (len(node_splits) - 1) // 2
    if raw_node_count > _PARSER_NODE_CAP:
        raise ValueError(
            f"File contains {raw_node_count} ::node blocks which exceeds the parser "
            f"hard cap of {_PARSER_NODE_CAP}. "
            "This is likely a malformed or malicious file."
        )

    # Parse all node blocks
    i = 1  # Start after preamble
    while i < len(node_splits) - 1:
        node_name = node_splits[i].strip()
        node_body = node_splits[i + 1]
        i += 2

        node = _parse_node_body(node_name, node_body, filepath)
        og_file.nodes.append(node)

    return og_file


__all__ = [
    "OGChangelogEntry",
    "OGFile",
    "OGFileMeta",
    "OGIndexEntry",
    "OGNode",
    "parse_og_file",
    "parse_og_text",
]
