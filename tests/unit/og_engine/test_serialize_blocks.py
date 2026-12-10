"""How the serializer writes nodes and files, and how graph_viz draws missing skills."""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest

from hachi.og_engine.graph_viz import render_dot
from hachi.og_engine.parser import OGFile, OGFileMeta, OGNode, parse_og_file
from hachi.og_engine.serializer import render_node, serialize_og_file

if TYPE_CHECKING:
    from pathlib import Path

FULL_NODE = OGNode(
    name="deploy",
    role="skill",
    scope="orchestrator",
    keywords=["ship", "release"],
    requires=["build"],
    requires_auth=["github"],
    dense="ship|release",
    warning="Careful.",
    summary="A summary.",
    full="::not a block\n->[:not=an edge]",
    steps=["Build", "Ship"],
    list_items=["::item"],
    table="| a |",
    code_blocks={"python": "print(1)", "sh": "ls"},
    example="An example.",
    note="A note.",
    reference={"url": "https://example.com"},
    assertions=["::x > 0"],
    edges=["->[:requires] build"],
)


def test_a_node_renders_edges_then_blocks_in_canonical_order() -> None:
    assert render_node(FULL_NODE).splitlines() == [
        "::node[deploy]",
        "->[:role=skill]",
        "->[:scope=orchestrator]",
        "->[:keywords=ship, release]",
        "->[:requires=build]",
        "->[:requires_auth=github]",
        "::dense",
        "ship|release",
        "::warning",
        "Careful.",
        "::summary",
        "A summary.",
        "::full",
        " ::not a block",
        " ->[:not=an edge]",
        "::steps",
        "1. Build",
        "2. Ship",
        "::list",
        " ::item",
        "::table",
        "| a |",
        "::code[lang=python]",
        "print(1)",
        "::code[lang=sh]",
        "ls",
        "::example",
        "An example.",
        "::note",
        "A note.",
        "::reference",
        "url: https://example.com",
        "::assertion",
        " ::x > 0",
        "::edges",
        "->[:requires] build",
    ]


def test_empty_fields_write_nothing() -> None:
    assert render_node(OGNode(name="bare", role="", scope="")) == "::node[bare]"


def test_a_full_node_round_trips_through_the_parser(tmp_path: Path) -> None:
    path = tmp_path / "deploy.og"
    path.write_text(serialize_og_file(OGFile(nodes=[FULL_NODE])), encoding="utf-8")

    [node] = parse_og_file(str(path)).nodes

    # Escaped marker lines stay text: block content is stripped, so only the first
    # line of ::full loses its escaping space, and list and assertion lines are
    # stripped one by one.
    expected = FULL_NODE.model_copy(
        update={"source_file": str(path), "full": "::not a block\n ->[:not=an edge]"}
    )
    assert node.model_dump() == expected.model_dump()


@pytest.mark.parametrize(
    ("meta", "written"),
    [
        (OGFileMeta(), None),
        (OGFileMeta(updated="2026-01-02"), None),
        (OGFileMeta(scope="all", title=""), None),
        (OGFileMeta(scope="worker"), ["::meta", "  scope: worker"]),
        (
            OGFileMeta(title="T", version="1", author="a", created="c", updated="u", domain="d"),
            [
                "::meta",
                "  title: T",
                "  version: 1",
                "  author: a",
                "  created: c",
                "  updated: u",
                "  domain: d",
                "  scope: all",
            ],
        ),
    ],
)
def test_the_meta_block_is_written_only_when_it_says_something(
    meta: OGFileMeta, written: list[str] | None
) -> None:
    text = serialize_og_file(OGFile(meta=meta))
    if written is None:
        assert "::meta" not in text
    else:
        assert text.split("\n\n")[0].splitlines() == written


def test_missing_skills_are_drawn_dashed() -> None:
    graph = {
        "nodes": [{"name": "a", "role": "skill", "direct": ["gone"]}],
        "edges": [["a", "gone"]],
        "roots": ["a"],
        "missing": ["gone"],
        "cyclic": [],
    }

    dot = render_dot(graph)

    assert '"gone" [label="gone\\n(missing)", style="rounded,dashed"' in dot
    assert '"a" -> "gone";' in dot
