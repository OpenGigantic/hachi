"""What a tool says when it can't work, so that the model doesn't try in vain (BB-776)."""

from __future__ import annotations

import sys
from collections.abc import Iterator
from pathlib import Path

import pytest

from hachi.core.agent import ToolRegistry
from hachi.core.config import install_command
from hachi.core.llm import ToolCall
from hachi.core.security import PermissionGate, generate_permissions_og
from hachi.tools.browser_tools import register_browser_tools
from hachi.tools.document_tools import register_document_tools
from hachi.tools.os_tools import register_os_tools
from hachi.tools.presentation_tools import register_presentation_tools


@pytest.fixture
def registry(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[ToolRegistry]:
    for module in ("pptx", "pypdf", "docx", "openpyxl", "playwright", "playwright.sync_api"):
        monkeypatch.setitem(sys.modules, module, None)
    rules = tmp_path / "device-permissions.og"
    rules.write_text(generate_permissions_og("guided", [str(tmp_path)]), encoding="utf-8")
    registry = ToolRegistry()
    gate = PermissionGate(rules)
    register_os_tools(registry, gate)
    register_document_tools(registry, gate)
    register_presentation_tools(registry)
    controller = register_browser_tools(registry)
    yield registry
    controller.close()


def _call(registry: ToolRegistry, name: str, **arguments: object) -> str:
    return str(registry.execute(ToolCall(id="1", name=name, input=dict(arguments))))


def test_a_presentation_without_its_part(registry: ToolRegistry) -> None:
    """The model tried to install it in 30 calls, until the turn reached its limit."""
    slides = [{"heading": "Bees", "bullets": ["They fly."]}]

    result = _call(registry, "generate_presentation", title="Bees", slides=slides)

    assert install_command("presentations") in result
    assert "Only the user can install it" in result


def test_a_spreadsheet_without_its_part(registry: ToolRegistry, tmp_path: Path) -> None:
    (tmp_path / "costs.xlsx").write_bytes(b"PK\x03\x04\xff")

    result = _call(registry, "read_file", path=str(tmp_path / "costs.xlsx"))

    assert install_command("files") in result
    assert "Only the user can install it" in result


@pytest.mark.parametrize(
    ("tool", "content", "instead"),
    [
        ("write_word_document", {"content": [{"type": "paragraph", "text": "Hi"}]}, "Word opens"),
        ("write_excel_workbook", {"sheets": [{"name": "A", "rows": [["a"]]}]}, "Excel opens"),
    ],
)
def test_a_new_document_without_its_part(
    registry: ToolRegistry, tmp_path: Path, tool: str, content: dict[str, object], instead: str
) -> None:
    result = _call(registry, tool, path=str(tmp_path / "a.docx"), **content)

    assert install_command("files") in result
    assert "Only the user can install it" in result
    assert instead in result
    assert not (tmp_path / "a.docx").exists()


def test_a_page_without_a_browser(registry: ToolRegistry) -> None:
    result = _call(registry, "browse_web", url="https://93.184.215.14/")

    assert install_command("browser") in result
    assert "-m playwright install chromium" in result
    assert "Only the user can install it" in result


def test_a_picture_is_for_another_tool(registry: ToolRegistry, tmp_path: Path) -> None:
    """`read_file` said that Hachi reads PNG pictures, when it couldn't read one."""
    (tmp_path / "photo.png").write_bytes(b"\x89PNG\r\n\x1a\n\x00\xff")

    result = _call(registry, "read_file", path=str(tmp_path / "photo.png"))

    assert "view_image" in result
    assert "vision" in result
