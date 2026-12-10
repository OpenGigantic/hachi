"""Lint an ``.og`` skill file for structure and token efficiency."""

from pathlib import Path
from typing import Any

from hachi.og_engine.engine._tokens import DENSE_TOKEN_BUDGET, estimate_tokens
from hachi.og_engine.parser import OGNode, parse_og_file

# Roles whose structural gaps (no index entry, no dense block) are errors, not warnings.
_SKILL_ROLES = frozenset({"skill", "native_integration"})


def _lint_result(path: Path, node_count: int, issues: list[dict[str, str]]) -> dict[str, Any]:
    """Assemble a lint report with an error/warning/info summary and an ``ok`` verdict."""
    errors = sum(1 for i in issues if i["level"] == "error")
    warnings = sum(1 for i in issues if i["level"] == "warning")
    info = sum(1 for i in issues if i["level"] == "info")
    return {
        "file": str(path),
        "ok": errors == 0,
        "node_count": node_count,
        "issues": issues,
        "summary": {"errors": errors, "warnings": warnings, "info": info},
    }


def lint_og_file(filepath: str | Path) -> dict[str, Any]:
    """Lint a single ``.og`` skill file for structural quality and token efficiency.

    Checks that authored/community skills follow the conventions the 3-pass loader
    relies on: every node is routable (has an ``::index`` entry + keywords), carries a
    within-budget ``::dense`` block for cheap Pass-2 peeking, has real Pass-3 content,
    and declares no dangling ``::index`` entries. Cross-file ``requires`` are reported
    as info (they may resolve elsewhere in the library), not errors.

    Returns:
        A report dict: ``file``, ``ok`` (no errors), ``node_count``, ``issues``
        (each ``{level, node, code, message}``), and a ``summary`` count map.
        ``ok`` is False only when there are errors; warnings are advisory.
    """
    path = Path(filepath)
    issues: list[dict[str, str]] = []

    def add(level: str, node: str, code: str, message: str) -> None:
        issues.append({"level": level, "node": node, "code": code, "message": message})

    if not path.exists():
        add("error", "*", "missing-file", f"File not found: {path}")
        return _lint_result(path, 0, issues)

    try:
        og = parse_og_file(str(path))
    except Exception as e:  # noqa: BLE001 - lint reports any parse failure as an issue
        add("error", "*", "parse-error", f"Failed to parse: {e}")
        return _lint_result(path, 0, issues)

    nodes = og.nodes
    node_names = {n.name for n in nodes}
    index_ids = {e.node_id for e in og.index}

    if not nodes:
        add("error", "*", "no-nodes", "No ::node blocks found - file defines no skills.")

    for entry in og.index:
        if entry.node_id not in node_names:
            add(
                "warning",
                entry.node_id,
                "dangling-index",
                f"::index lists '{entry.node_id}' but no matching ::node exists.",
            )

    for node in nodes:
        issues.extend(_node_issues(node, node_names, index_ids))

    return _lint_result(path, len(nodes), issues)


def _node_issues(node: OGNode, node_names: set[str], index_ids: set[str]) -> list[dict[str, str]]:
    """Return one node's lint issues, in the order the report lists them."""
    issues: list[dict[str, str]] = []

    def add(level: str, code: str, message: str) -> None:
        issues.append({"level": level, "node": node.name, "code": code, "message": message})

    structural_level = "error" if node.role in _SKILL_ROLES else "warning"

    if node.name not in index_ids:
        add(
            structural_level,
            "missing-index",
            "Node has no ::index entry - it won't be routable in Pass 1.",
        )
    if not node.keywords:
        add("warning", "no-keywords", "Node has no keywords - it won't surface in search_skills.")
    if not node.dense.strip():
        add(
            structural_level,
            "missing-dense",
            "Node has no ::dense block - Pass 2 (cheap peek) falls back to heavier blocks.",
        )
    elif (tokens := estimate_tokens(node.dense)) > DENSE_TOKEN_BUDGET:
        add(
            structural_level,
            "dense-over-budget",
            f"::dense is ~{tokens} tokens; budget is {DENSE_TOKEN_BUDGET}. Compress it.",
        )
    has_content = any(
        [
            node.full.strip(),
            node.steps,
            node.code_blocks,
            node.table.strip(),
            node.list_items,
            node.summary.strip(),
        ]
    )
    if not has_content:
        add(
            "info",
            "empty-node",
            "Node has metadata but no Pass-3 content (full/steps/code/table).",
        )
    for dep in node.requires:
        if dep not in node_names:
            add(
                "info",
                "external-requires",
                f"requires '{dep}' is not defined in this file "
                "(ensure it exists elsewhere in your skill library).",
            )
    return issues
