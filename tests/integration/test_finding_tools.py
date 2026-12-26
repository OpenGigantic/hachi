"""BB-777: a search for skills also tells the model which optional tools fit."""

from __future__ import annotations

from collections.abc import Iterator

import pytest

from hachi.core.agent import ToolRegistry
from hachi.core.config import get_hachi_paths
from hachi.core.llm import ToolCall
from hachi.gateway.orchestrator import boot_agent


@pytest.fixture
def registry(isolated_hachi_home: object) -> Iterator[ToolRegistry]:
    paths = get_hachi_paths()
    paths.config_dir.mkdir(parents=True, exist_ok=True)
    paths.global_config_toml.write_text('[memory]\nbackend = "fts5_only"\n', encoding="utf-8")
    session = boot_agent()
    yield session.loop.registry
    session.shutdown()


def _call(registry: ToolRegistry, name: str, **arguments: str) -> str:
    return str(registry.execute(ToolCall(id="1", name=name, input=dict(arguments))))


def _tools_in(registry: ToolRegistry, group: str) -> set[str]:
    always = {schema["name"] for schema in registry.get_schemas(set())}
    return {schema["name"] for schema in registry.get_schemas({group})} - always


# The first queries are the ones that sarvam-105b sent.
@pytest.mark.parametrize(
    ("query", "group", "tool"),
    [
        ("reminders", "schedule", "list_schedules"),
        ("reminder schedule due date alert", "schedule", "list_schedules"),
        ("reminder calendar alert", "schedule", "list_schedules"),
        ("MCP server setup configuration", "mcp_servers", "list_mcp_servers"),
        ("image color analyze picture", "vision", "view_image"),
        ("save skill author create", "authoring", "save_skill"),
        ("powerpoint slides", "presentations", "generate_presentation"),
        ("a Word document", "documents", "write_word_document"),
        ("create docx letter", "documents", "write_word_document"),
        ("excel spreadsheet budget", "documents", "write_excel_workbook"),
        ("xlsx", "documents", "write_excel_workbook"),
    ],
)
def test_a_search_names_the_tools_that_fit(
    registry: ToolRegistry, query: str, group: str, tool: str
) -> None:
    result = _call(registry, "search_skills", query=query)

    assert f'use_tools(group="{group}")' in result
    assert tool in result
    assert tool in _tools_in(registry, group)
    assert "Activated" in _call(registry, "use_tools", group=group)


def test_a_search_that_fits_no_tool_names_none(registry: ToolRegistry) -> None:
    assert "use_tools" not in _call(registry, "search_skills", query="kubernetes sourdough")


def test_every_optional_tool_has_a_group_that_tells_its_purpose(registry: ToolRegistry) -> None:
    assert _tools_in(registry, "integrations") == set()
