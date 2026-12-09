"""How parse_og_file stores each ::node edge and content block on the OGNode."""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest

from hachi.og_engine.parser import OGFile, parse_og_file

if TYPE_CHECKING:
    from pathlib import Path


def _parse(tmp_path: Path, text: str, *, newline: str = "\n") -> OGFile:
    path = tmp_path / "skill.og"
    path.write_bytes(text.replace("\n", newline).encode("utf-8"))
    return parse_og_file(str(path))


EVERY_BLOCK = """::node[deploy]
->[:role=skill]
->[:scope=orchestrator]
->[:keywords=ship, release]
->[:requires=build, test]
->[:requires_auth=github]
->[:unknown=ignored]
::dense
ship|release
::full
The full text.
::summary
A summary.
::table
| a | b |
::warning
Careful.
::note
A note.
::example
An example.
::reference
url: https://example.com
title = Docs
::traverse
priority: high
::config
region=eu
::tool
name: deploy_tool
::list
- one
- two
::edges
->[:requires] build
::assertion
branch == main

tests_pass
::steps
1. Build
2.Test
Ship
::code[lang=python]
print("hi")
::code
plain
::schema-def
ignored
"""


def test_every_edge_and_block_lands_on_its_field(tmp_path: Path) -> None:
    [node] = _parse(tmp_path, EVERY_BLOCK).nodes

    assert (node.role, node.scope) == ("skill", "orchestrator")
    assert node.keywords == ["ship", "release"]
    assert node.requires == ["build", "test"]
    assert node.requires_auth == ["github"]
    assert node.dense == "ship|release"
    assert node.full == "The full text."
    assert node.summary == "A summary."
    assert node.table == "| a | b |"
    assert node.warning == "Careful."
    assert node.note == "A note."
    assert node.example == "An example."
    assert node.reference == {"url": "https://example.com", "title": "Docs"}
    assert node.traverse == {"priority": "high"}
    assert node.config == {"region": "eu"}
    assert node.tool_def == {"name": "deploy_tool"}
    assert node.list_items == ["- one", "- two"]
    assert node.edges == ["->[:requires] build"]
    assert node.assertions == ["branch == main", "tests_pass"]
    assert node.steps == ["Build", "Test", "Ship"]
    assert node.code_blocks == {"python": 'print("hi")', "text": "plain"}
    assert node.api_defs == {}


def test_plural_block_names_parse_as_the_singular(tmp_path: Path) -> None:
    text = "::node[a]\n::assertions\nx > 0\n::notes\nhi\n::examples\nex\n::configs\nk=v\n"
    [node] = _parse(tmp_path, text).nodes

    assert (node.assertions, node.note, node.example, node.config) == (
        ["x > 0"],
        "hi",
        "ex",
        {"k": "v"},
    )


def test_a_later_block_of_the_same_type_replaces_the_earlier_one(tmp_path: Path) -> None:
    [node] = _parse(tmp_path, "::node[a]\n::dense\nfirst\n::dense\nsecond\n").nodes

    assert node.dense == "second"


def test_an_api_block_is_validated_and_defaults_to_get(tmp_path: Path) -> None:
    text = (
        "::node[a]\n::api[lookup]\nendpoint=https://api.example.com\n"
        'schema={"type": "object"}\n::api\nendpoint=https://ignored.example.com\n'
    )
    [node] = _parse(tmp_path, text).nodes

    assert node.api_defs == {
        "lookup": {
            "endpoint": "https://api.example.com",
            "schema": '{"type": "object"}',
            "method": "GET",
        }
    }


@pytest.mark.parametrize(
    ("block", "message"),
    [
        ("method=POST", "Missing 'endpoint' in ::api\\[x\\] of node 'a'"),
        ("endpoint=https://e\nschema={bad", "Invalid JSON schema in ::api\\[x\\] of node 'a'"),
        ("endpoint=https://e\nheaders=[1,", "Invalid JSON headers in ::api\\[x\\] of node 'a'"),
        ("endpoint=https://e\nschema=" + "[" * 30 + "]" * 30, "nesting depth exceeds"),
    ],
)
def test_an_invalid_api_block_rejects_the_file(tmp_path: Path, block: str, message: str) -> None:
    with pytest.raises(ValueError, match=message):
        _parse(tmp_path, f"::node[a]\n::api[x]\n{block}\n")


def test_index_rows_tolerate_a_bad_confidence_and_short_rows(tmp_path: Path) -> None:
    text = "::index\n# header\na | step | all | 0.5 | k1, k2\nb | t | s | high\nc\n::node[a]\n"
    index = _parse(tmp_path, text).index

    assert [(e.node_id, e.node_type, e.scope, e.confidence, e.keywords) for e in index] == [
        ("a", "step", "all", 0.5, ["k1", "k2"]),
        ("b", "t", "s", 1.0, []),
    ]


def test_windows_line_endings_parse_like_unix_ones(tmp_path: Path) -> None:
    unix = _parse(tmp_path, EVERY_BLOCK)
    windows = _parse(tmp_path, EVERY_BLOCK, newline="\r\n")

    assert windows.model_dump() == unix.model_dump()
