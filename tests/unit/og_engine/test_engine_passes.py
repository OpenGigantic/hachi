"""SkillEngine's peek and resolve passes, search visibility, lint levels, and the usage file."""

from __future__ import annotations

import json
from typing import TYPE_CHECKING

import pytest

import hachi.og_engine.engine._base as engine_base
from hachi.og_engine.engine import SkillEngine, lint_og_file

if TYPE_CHECKING:
    from pathlib import Path

EVERY_BLOCK = """::index
deploy | skill | all | 1.0 | ship, release
::node[deploy]
->[:role=skill]
->[:keywords=ship]
->[:requires=build]
::dense
ship|release
::summary
A summary.
::full
Full text.
::steps
1. Build
2. Ship
::code[lang=sh]
make ship
::table
| env | url |
::list
- one
::example
An example.
::note
A note.
::reference
url: https://example.com
::assertion
branch == main
::edges
->[:requires] test
::warning
Careful.
"""


@pytest.fixture
def engine(tmp_path: Path) -> SkillEngine:
    skills = tmp_path / "skills"
    skills.mkdir()
    (skills / "ops.og").write_text(EVERY_BLOCK, encoding="utf-8")
    engine = SkillEngine()
    engine.load_directory(skills)
    return engine


def test_resolve_all_renders_every_block_in_order(engine: SkillEngine) -> None:
    assert engine.resolve_node("deploy", ["all"]).split("\n") == [
        "=== SKILL: deploy (role: skill) ===",
        "",
        "⚠️ WARNING: Careful.",
        "",
        "--- Summary (dense) ---",
        "ship|release",
        "",
        "--- Summary ---",
        "A summary.",
        "",
        "--- Full Details ---",
        "Full text.",
        "",
        "--- Steps ---",
        "  1. Build",
        "  2. Ship",
        "",
        "--- Code [sh] ---",
        "make ship",
        "",
        "--- Data ---",
        "| env | url |",
        "",
        "--- Items ---",
        "  - one",
        "",
        "--- Example ---",
        "An example.",
        "",
        "--- Note ---",
        "A note.",
        "",
        "--- Reference ---",
        "url: https://example.com",
        "",
        "--- MANDATORY ASSERTIONS (run these before proceeding) ---",
        "  - branch == main",
        '  Call check_skill_assertions(name="deploy", params=...) with your intended '
        "parameter values before executing this skill's steps.",
        "",
        "--- Relationships ---",
        "  ->[:requires] test",
        "",
        "--- Dependencies (call load_skill on these only if needed) ---",
        "  build, test",
    ]


def test_resolve_renders_only_the_requested_blocks(engine: SkillEngine) -> None:
    text = engine.resolve_node("deploy", ["steps", "unknown"])

    assert "--- Steps ---" in text
    assert "--- Full Details ---" not in text
    assert text.endswith("  build, test")


def test_peek_lists_each_block_cost_in_manifest_order(engine: SkillEngine) -> None:
    view = engine.peek(["deploy", "nope"])

    assert list(view["deploy"]["available_blocks"]) == [
        "full",
        "steps",
        "code",
        "table",
        "list",
        "example",
        "assertions",
        "note",
        "reference",
    ]
    assert view["deploy"]["dense"] == "ship|release"
    assert view["nope"] == {"error": "Skill 'nope' not found."}


def test_keywords_declared_only_in_the_index_are_searchable(engine: SkillEngine) -> None:
    assert [hit["name"] for hit in engine.search("release")] == ["deploy"]


def test_duplicate_skill_names_round_trip(engine: SkillEngine, tmp_path: Path) -> None:
    copy = tmp_path / "copy.og"
    copy.write_text(
        "::node[deploy]\n->[:keywords=ship]\n::dense\nCopy summary\n::full\nCopy body\n",
        encoding="utf-8",
    )
    engine.load_file(copy)

    names = sorted(hit["name"] for hit in engine.search("ship"))
    assert names == ["copy:deploy", "ops:deploy"]
    views = engine.peek(names)
    assert views["copy:deploy"]["dense"] == "Copy summary"
    assert views["ops:deploy"]["dense"] == "ship|release"
    assert "Copy body" in engine.resolve_node("copy:deploy", ["full"])
    assert "Full text." in engine.resolve_node("ops:deploy", ["full"])

    message = "Several skills match 'deploy', so use one of these names: copy:deploy, ops:deploy."
    assert engine.peek(["deploy"])["deploy"] == {"error": message}
    assert engine.resolve_node("deploy") == f"Error: {message}"


def test_duplicate_skill_hints_respect_scope(engine: SkillEngine, tmp_path: Path) -> None:
    private = tmp_path / "private.og"
    private.write_text(
        "::node[deploy]\n->[:scope=admin]\n->[:keywords=ship]\n::dense\nSecret\n",
        encoding="utf-8",
    )
    engine.load_file(private)
    worker = engine.with_role("worker")

    assert len(engine.search("ship")) == 2
    assert [hit["name"] for hit in worker.search("ship")] == ["ops:deploy"]
    assert worker.peek(["deploy"])["deploy"] == {"error": "Use 'ops:deploy' for 'deploy'."}
    assert worker.resolve_node("deploy") == "Error: Use 'ops:deploy' for 'deploy'."
    assert worker.resolve_node("private:deploy").startswith("Error:")


def test_duplicate_skills_hidden_from_role_look_missing(tmp_path: Path) -> None:
    worker = SkillEngine(agent_role="worker")
    for stem in ("one", "two"):
        path = tmp_path / f"{stem}.og"
        path.write_text("::node[deploy]\n->[:scope=admin]\n::dense\nSecret\n", encoding="utf-8")
        worker.load_file(path)

    assert worker.search("deploy") == []
    assert worker.peek(["deploy"])["deploy"] == {"error": "Skill 'deploy' not found."}
    assert worker.resolve_node("deploy") == "Error: Skill 'deploy' not found in the loaded skills."


def test_a_node_hidden_by_scope_is_not_a_search_result(tmp_path: Path) -> None:
    skills = tmp_path / "skills"
    skills.mkdir()
    (skills / "mixed.og").write_text(
        "::node[public_one]\n->[:keywords=deploy]\n::dense\np\n"
        "::node[admin_one]\n->[:scope=admin]\n->[:keywords=deploy]\n::dense\na\n",
        encoding="utf-8",
    )
    engine = SkillEngine(agent_role="analyst")
    engine.load_directory(skills)

    assert [hit["name"] for hit in engine.search("deploy")] == ["public_one"]


def test_lint_levels_depend_on_the_role(tmp_path: Path) -> None:
    path = tmp_path / "gaps.og"
    path.write_text("::node[s]\n->[:role=skill]\n::node[e]\n->[:role=env]\n", encoding="utf-8")

    levels = {(i["node"], i["code"]): i["level"] for i in lint_og_file(path)["issues"]}

    assert levels == {
        ("s", "missing-index"): "error",
        ("s", "no-keywords"): "warning",
        ("s", "missing-dense"): "error",
        ("s", "empty-node"): "info",
        ("e", "missing-index"): "warning",
        ("e", "no-keywords"): "warning",
        ("e", "missing-dense"): "warning",
        ("e", "empty-node"): "info",
    }


@pytest.mark.parametrize(
    "content",
    ["{not json", "[]", "[" * 100_000 + "]" * 100_000],
    ids=["corrupt", "non-object", "too deep"],
)
def test_an_unreadable_usage_file_starts_fresh_and_is_quarantined(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, content: str
) -> None:
    usage = tmp_path / "skill_usage.json"
    usage.write_text(content, encoding="utf-8")

    class _Paths:
        skill_usage_json = usage

    monkeypatch.setattr(engine_base, "get_hachi_paths", lambda: _Paths)

    engine = SkillEngine()

    assert engine._usage == {}
    assert [p.name.split("-")[0] for p in tmp_path.glob("skill_usage.json.corrupt-*")] == [
        "skill_usage.json.corrupt"
    ]
    engine.record_use("deploy")
    assert json.loads(usage.read_text(encoding="utf-8"))["deploy"]["use_count"] == 1
