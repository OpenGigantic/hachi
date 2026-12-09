"""Parse the file-level blocks in the preamble: ::meta, ::index, ::schema, ::changelog."""

import contextlib
import re

from hachi.og_engine.parser._models import OGChangelogEntry, OGFileMeta, OGIndexEntry

# File-level block patterns (appear in the preamble before any ::node)
# NOTE: Use \Z (end of entire string) instead of $ because re.MULTILINE
# makes $ match end-of-line, which would prematurely terminate the capture.
META_PATTERN = re.compile(r"^::meta\s*\n(.*?)(?=^::|\Z)", re.MULTILINE | re.DOTALL)
INDEX_PATTERN = re.compile(r"^::index\s*\n(.*?)(?=^::|\Z)", re.MULTILINE | re.DOTALL)
SCHEMA_PATTERN = re.compile(r"^::schema\s*\n(.*?)(?=^::|\Z)", re.MULTILINE | re.DOTALL)
CHANGELOG_PATTERN = re.compile(r"^::changelog\s*\n(.*?)(?=^::|\Z)", re.MULTILINE | re.DOTALL)


def _parse_meta(preamble: str) -> OGFileMeta:
    """Parse the ::meta block from the file preamble.

    Extracts file-level identity, versioning, and integrity metadata.

    Args:
        preamble: The raw text before the first ::node.

    Returns:
        A populated OGFileMeta object.
    """
    meta = OGFileMeta()
    match = META_PATTERN.search(preamble)
    if not match:
        return meta

    data = _parse_key_value_block(match.group(1))
    meta.title = data.get("title", "")
    meta.version = data.get("version", "")
    meta.author = data.get("author", "")
    meta.created = data.get("created", "")
    meta.updated = data.get("updated", "")
    meta.domain = data.get("domain", "")
    meta.scope = data.get("scope", "all")
    meta.tools = data.get("tools", "")
    meta.min_agent_version = data.get("min-agent-version", "")
    meta.checksum = data.get("checksum", "")
    return meta


def _parse_index(preamble: str) -> list[OGIndexEntry]:
    """Parse the ::index routing table from the file preamble.

    The index is the single most critical structure in ObjectGraph. It gives
    the agent a complete map of every node in the file (~30 tokens) so it can
    make O(1) routing decisions without reading any node content.

    Expected format (pipe-delimited):
        # node-id | type | scope | conf | query-keywords
        install   | step | all   | 0.99 | install, setup, pip

    Args:
        preamble: The raw text before the first ::node.

    Returns:
        A list of OGIndexEntry objects.
    """
    entries: list[OGIndexEntry] = []
    match = INDEX_PATTERN.search(preamble)
    if not match:
        return entries

    for raw_line in match.group(1).splitlines():
        line = raw_line.strip()
        if not line or line.startswith(("#", "::")):
            continue

        parts = [p.strip() for p in line.split("|")]
        if len(parts) < 2:
            continue

        entry = OGIndexEntry(node_id=parts[0])

        if len(parts) >= 2:
            entry.node_type = parts[1]
        if len(parts) >= 3:
            entry.scope = parts[2]
        if len(parts) >= 4:
            with contextlib.suppress(ValueError):
                entry.confidence = float(parts[3])
        if len(parts) >= 5:
            entry.keywords = [kw.strip() for kw in parts[4].split(",") if kw.strip()]

        entries.append(entry)

    return entries


def _parse_schema(preamble: str) -> dict[str, str]:
    """Parse the ::schema block from the file preamble.

    Contains domain type definitions (node-types, edge-types, scope-levels)
    that constrain valid values within the file.

    Args:
        preamble: The raw text before the first ::node.

    Returns:
        A dictionary of schema definitions.
    """
    match = SCHEMA_PATTERN.search(preamble)
    if not match:
        return {}
    return _parse_key_value_block(match.group(1))


def _parse_changelog(preamble: str) -> list[OGChangelogEntry]:
    """Parse the ::changelog block from the file preamble.

    Enables delta loading: agents that have previously read this file check
    only the changelog to discover what changed, then fetch only modified nodes.

    Expected format (pipe-delimited):
        2025-04-15 | added   | node[kubernetes-deploy] | New Kubernetes support
        2025-04-10 | updated | node[install]           | Added --legacy-peer-deps flag

    Args:
        preamble: The raw text before the first ::node.

    Returns:
        A list of OGChangelogEntry objects.
    """
    entries: list[OGChangelogEntry] = []
    match = CHANGELOG_PATTERN.search(preamble)
    if not match:
        return entries

    for raw_line in match.group(1).splitlines():
        line = raw_line.strip()
        if not line or line.startswith(("#", "::")):
            continue

        parts = [p.strip() for p in line.split("|")]
        if len(parts) < 3:
            continue

        entry = OGChangelogEntry(
            date=parts[0],
            action=parts[1],
            target=parts[2],
            description=parts[3] if len(parts) >= 4 else "",
        )
        entries.append(entry)

    return entries


def _parse_key_value_block(text: str) -> dict[str, str]:
    """Parse a block of key=value or key: value pairs into a dictionary.

    Supports both `key=value` and `key: value` formats.
    Lines starting with '#' are treated as comments and skipped.

    Args:
        text: The raw block content.

    Returns:
        A dictionary of parsed key-value pairs.
    """
    result: dict[str, str] = {}
    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue

        # Try key=value first, then key: value
        if "=" in line:
            key, _, value = line.partition("=")
        elif ":" in line:
            key, _, value = line.partition(":")
        else:
            continue

        result[key.strip()] = value.strip()
    return result
