"""Tests for the bundled nuget.og skill."""

from __future__ import annotations

from hachi.core.skills._skill_packs import _default_skills_root
from hachi.og_engine.engine import SkillEngine


def test_nuget_skill_loads_and_routes() -> None:
    """nuget.og loads cleanly and routes .NET NuGet queries to core_nuget."""
    nuget_path = _default_skills_root() / "technical" / "nuget.og"
    assert nuget_path.is_file()

    engine = SkillEngine()
    engine.load_file(nuget_path)

    assert engine.failed_files == []
    node = engine.get_node("nuget:core_nuget")
    assert node is not None
    assert node.name == "core_nuget"

    assert "get_nuget_package_versions" in node.api_defs
    api = node.api_defs["get_nuget_package_versions"]
    assert api["method"] == "GET"
    assert api["endpoint"] == "https://api.nuget.org/v3-flatcontainer/{package}/index.json"
    assert api["fields"] == "versions"

    results = engine.search("nuget dotnet package version")
    assert any(r["name"] == "core_nuget" for r in results)

    assert node.assertions == ['assert package != "" "A NuGet package ID is required."']
