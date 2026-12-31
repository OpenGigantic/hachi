"""Tests for SkillEngine.search top_k and qualified_id wired to search_skills and CLI."""

from __future__ import annotations

import json
from pathlib import Path

from typer.testing import CliRunner

from hachi.cli.main import app
from hachi.core.agent import ToolRegistry
from hachi.core.llm import ToolCall
from hachi.og_engine.engine import SkillEngine
from hachi.tools.og_tools import DEFAULT_SEARCH_TOP_K, register_og_tools


def _write_many_skills(skills_dir: Path, count: int) -> None:
    for i in range(count):
        (skills_dir / f"deploy_{i:02d}.og").write_text(
            f"::meta\nname: deploy_{i:02d}\nversion: 1.0\n\n"
            f"::node[deploy_{i:02d}]\n"
            f"::keywords\ndeploy, release, service_{i:02d}\n"
            f"::dense\ndeploy|service_{i:02d}\n",
            encoding="utf-8",
        )


def test_skill_engine_search_honors_top_k_and_emits_qualified_id(tmp_path: Path) -> None:
    """SkillEngine.search truncates to top_k and includes qualified_id on every hit."""
    _write_many_skills(tmp_path, 20)
    engine = SkillEngine()
    engine.load_directory(tmp_path)

    all_hits = engine.search("deploy")
    assert len(all_hits) == 20
    assert all("qualified_id" in hit and hit["qualified_id"] for hit in all_hits)

    top_three = engine.search("deploy", top_k=3)
    assert len(top_three) == 3
    assert [h["qualified_id"] for h in top_three] == [h["qualified_id"] for h in all_hits[:3]]
    assert engine.search("deploy", top_k=0) == []


def test_search_skills_tool_applies_default_and_explicit_top_k(tmp_path: Path) -> None:
    """The agent's search_skills tool bounds Pass-1 results by default and honors top_k."""
    _write_many_skills(tmp_path, DEFAULT_SEARCH_TOP_K + 5)
    engine = SkillEngine()
    engine.load_directory(tmp_path)
    registry = ToolRegistry()
    register_og_tools(registry, engine)

    default_hits = json.loads(
        str(registry.execute(ToolCall(id="1", name="search_skills", input={"query": "deploy"})))
    )
    assert len(default_hits) == DEFAULT_SEARCH_TOP_K
    assert all("qualified_id" in hit for hit in default_hits)

    narrow_hits = json.loads(
        str(
            registry.execute(
                ToolCall(id="2", name="search_skills", input={"query": "deploy", "top_k": 4})
            )
        )
    )
    assert len(narrow_hits) == 4
    assert [h["qualified_id"] for h in narrow_hits] == [h["qualified_id"] for h in default_hits[:4]]


def test_cli_skill_search_honors_top_k(monkeypatch, tmp_path: Path) -> None:
    """hachi skill search --top-k forwards the cap to SkillEngine.search."""
    skills_dir = tmp_path / "skills"
    skills_dir.mkdir()
    _write_many_skills(skills_dir, 6)
    monkeypatch.setattr("hachi.gateway.workspace.get_skills_dir", lambda: skills_dir)
    monkeypatch.setattr(Path, "home", lambda: tmp_path)

    result = CliRunner().invoke(app, ["skill", "search", "deploy", "--top-k", "2", "--json"])
    assert result.exit_code == 0, result.output
    payload = json.loads(result.output)
    assert len(payload["matches"]) == 2
    assert all("qualified_id" in m for m in payload["matches"])
