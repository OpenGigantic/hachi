"""Parse one ::node block: its metadata edges and content blocks."""

import json
import re

from hachi.og_engine.parser._blocks import _parse_key_value_block
from hachi.og_engine.parser._models import OGNode

# Maximum nesting depth allowed when parsing JSON structures inside .og files
# (::api schema/headers blocks). Deeply nested payloads can exhaust the call stack via
# recursive descent in json.loads, so the parser checks depth before calling it.
_JSON_MAX_DEPTH: int = 20

EDGE_PATTERN = re.compile(r"^->\[:(.+?)=(.+?)\]", re.MULTILINE)
BLOCK_PATTERN = re.compile(
    r"^::(dense|assertion|steps|config|tool|api|full|code|list|table|warning|note|example|reference|edges|traverse|summary|schema-def)"
    # Accept an optional trailing plural "s" OUTSIDE the capture group, so shipped
    # skills using ::assertions / ::notes / ::examples / ::tables / ::configs parse
    # to the same canonical singular block_type (group 1) the dispatch chain expects.
    # The \b still rejects unrelated longer words (e.g. ::assertionfoo).
    r"s?\b"
    r"(?:\[(.+?)\])?",
    re.MULTILINE,
)


# Metadata edges (->[:key=value]) that set a node field: as text, or as a comma list.
_EDGE_TEXT_FIELDS = frozenset({"role", "scope"})
_EDGE_LIST_FIELDS = frozenset({"keywords", "requires", "requires_auth"})

# Content blocks by how their cleaned text is stored, mapped to the OGNode field.
_TEXT_BLOCKS = {
    "dense": "dense",
    "full": "full",
    "table": "table",
    "warning": "warning",
    "note": "note",
    "example": "example",
    "summary": "summary",
}
_KEY_VALUE_BLOCKS = {
    "reference": "reference",
    "traverse": "traverse",
    "config": "config",
    "tool": "tool_def",
}
_LINE_BLOCKS = {"list": "list_items", "edges": "edges", "assertion": "assertions"}


def _parse_node_body(name: str, body: str, source_file: str) -> OGNode:
    """Parse the body text of a single node into a structured OGNode.

    Extracts all metadata edges (->[:key=value]) and content blocks
    (::dense, ::full, ::code, ::steps, etc.) from the raw text between
    this ::node declaration and the next.

    Args:
        name: The node's identifier.
        body: The raw text between this ::node and the next ::node.
        source_file: The originating file path.

    Returns:
        A fully populated OGNode.
    """
    node = OGNode(name=name, source_file=source_file)
    _apply_edges(node, body)

    # Extract content blocks
    block_positions = [
        (m.group(1), m.group(2), m.start(), m.end()) for m in BLOCK_PATTERN.finditer(body)
    ]

    for idx, (block_type, block_arg, _start, end) in enumerate(block_positions):
        if idx + 1 < len(block_positions):
            next_start = block_positions[idx + 1][2]
            block_content = _clean_block_content(body[end:next_start])
        else:
            block_content = _clean_block_content(body[end:])
        _apply_block(node, block_type, block_arg, block_content)

    return node


def _apply_edges(node: OGNode, body: str) -> None:
    """Set the node fields that the body's metadata edges declare."""
    for match in EDGE_PATTERN.finditer(body):
        key = match.group(1).strip()
        value = match.group(2).strip()
        if key in _EDGE_TEXT_FIELDS:
            setattr(node, key, value)
        elif key in _EDGE_LIST_FIELDS:
            setattr(node, key, [item.strip() for item in value.split(",")])


def _apply_block(node: OGNode, block_type: str, block_arg: str | None, content: str) -> None:
    """Store one content block on the node; an unknown block type is ignored."""
    if block_type in _TEXT_BLOCKS:
        setattr(node, _TEXT_BLOCKS[block_type], content)
    elif block_type in _KEY_VALUE_BLOCKS:
        setattr(node, _KEY_VALUE_BLOCKS[block_type], _parse_key_value_block(content))
    elif block_type in _LINE_BLOCKS:
        lines = [line.strip() for line in content.splitlines() if line.strip()]
        setattr(node, _LINE_BLOCKS[block_type], lines)
    elif block_type == "code":
        lang = block_arg.replace("lang=", "") if block_arg and "lang=" in block_arg else "text"
        node.code_blocks[lang] = content
    elif block_type == "steps":
        # Strip existing numbering (e.g., "1. Read the code" → "Read the code")
        raw_steps = [line.strip() for line in content.splitlines() if line.strip()]
        node.steps = [re.sub(r"^\d+\.\s*", "", step) for step in raw_steps]
    elif block_type == "api" and block_arg:
        node.api_defs[block_arg] = _parse_api_block(node.name, block_arg, content)


def _parse_api_block(name: str, block_arg: str, content: str) -> dict[str, str]:
    """Parse an ::api[name] block, validating its JSON and requiring an endpoint.

    Raises:
        ValueError: If the schema or headers JSON is invalid or too deeply nested,
            or the endpoint is missing.
    """
    api_def = _parse_key_value_block(content)
    # Strict JSON validation for LLM Tool Generation
    if "schema" in api_def:
        try:
            # Guard against deeply nested JSON before parsing.
            _check_json_depth(api_def["schema"])
            json.loads(api_def["schema"])
        except json.JSONDecodeError as e:
            raise ValueError(
                f"Invalid JSON schema in ::api[{block_arg}] of node '{name}': {e}"
            ) from e
    if "headers" in api_def:
        try:
            # Guard against deeply nested JSON before parsing.
            _check_json_depth(api_def["headers"])
            json.loads(api_def["headers"])
        except json.JSONDecodeError as e:
            raise ValueError(
                f"Invalid JSON headers in ::api[{block_arg}] of node '{name}': {e}"
            ) from e

    # Check required fields
    if "endpoint" not in api_def:
        raise ValueError(f"Missing 'endpoint' in ::api[{block_arg}] of node '{name}'")
    if "method" not in api_def:
        api_def["method"] = "GET"
    return api_def


def _clean_block_content(raw: str) -> str:
    """Strip noise from extracted block content.

    Removes:
        - ::end markers (explicit block terminators)
        - Comment divider lines (# ──────...)
        - Leading/trailing whitespace

    Args:
        raw: The raw text extracted between two :: block markers.

    Returns:
        Cleaned content string.
    """
    lines = []
    for line in raw.splitlines():
        stripped = line.strip()
        # Skip ::end markers
        if stripped == "::end":
            continue
        # Skip decorative comment dividers (lines that are mostly ─, =, -, #)
        if stripped.startswith("#") and len(stripped) > 3:
            non_decorator = stripped.lstrip("#").strip()
            if non_decorator and all(c in "─═━─-=~ " for c in non_decorator):
                continue
        lines.append(line)
    return "\n".join(lines).strip()


def _check_json_depth(text: str, max_depth: int = _JSON_MAX_DEPTH) -> None:
    """Raise ValueError if the JSON string nests deeper than ``max_depth``.

    Scans the raw text character by character rather than doing a full parse,
    so the input is rejected before recursion starts. This is a
    defense-in-depth guard against payloads crafted to exhaust the call stack
    via Python's recursive-descent json parser.

    Args:
        text: The raw JSON string to inspect.
        max_depth: Maximum allowed nesting depth (objects + arrays combined).

    Raises:
        ValueError: If the nesting depth exceeds ``max_depth``.
    """
    depth = 0
    in_string = False
    escape_next = False
    for ch in text:
        if escape_next:
            escape_next = False
            continue
        if ch == "\\":
            if in_string:
                escape_next = True
            continue
        if ch == '"':
            in_string = not in_string
            continue
        if in_string:
            continue
        if ch in ("{", "["):
            depth += 1
            if depth > max_depth:
                raise ValueError(
                    f"JSON nesting depth exceeds limit of {max_depth}; "
                    "file rejected to prevent stack exhaustion"
                )
        elif ch in ("}", "]"):
            depth -= 1
