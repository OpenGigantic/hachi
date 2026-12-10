"""Notion pages service.

Handles creating, reading, and updating pages in the Notion workspace.
"""

from __future__ import annotations

import re
from typing import TYPE_CHECKING, Any

from hachi.integrations.notion.service import NotionService

if TYPE_CHECKING:
    from hachi.core.agent import ToolRegistry

# Notion caps one rich-text item at 2,000 characters.
_TEXT_LIMIT = 2000
_HEADINGS = (("# ", "heading_1"), ("## ", "heading_2"), ("### ", "heading_3"))
_NUMBERED_RE = re.compile(r"^\d+\.\s")


def _text_block(kind: str, text: str) -> dict[str, Any]:
    """Return a Notion block of ``kind`` holding ``text``."""
    return {
        "object": "block",
        "type": kind,
        kind: {"rich_text": [{"type": "text", "text": {"content": text}}]},
    }


def _code_blocks(text: str, *, at_least_one: bool) -> list[dict[str, Any]]:
    """Split a code block's text into Notion code blocks of at most 2,000 characters."""
    end = max(1, len(text)) if at_least_one else len(text)
    return [
        {
            "object": "block",
            "type": "code",
            "code": {
                "language": "plain text",
                "rich_text": [{"type": "text", "text": {"content": text[i : i + _TEXT_LIMIT]}}],
            },
        }
        for i in range(0, end, _TEXT_LIMIT)
    ]


def _flush_paragraph(paragraph: list[str], blocks: list[dict[str, Any]]) -> None:
    """Move the buffered paragraph lines into ``blocks`` as paragraph blocks."""
    text = "\n".join(paragraph).strip()
    blocks.extend(
        _text_block("paragraph", text[i : i + _TEXT_LIMIT])
        for i in range(0, len(text), _TEXT_LIMIT)
    )
    paragraph.clear()


def _line_block(stripped: str) -> dict[str, Any] | None:
    """Return the block a single Markdown line becomes, or None for paragraph text."""
    if stripped in ("---", "***"):
        return {"object": "block", "type": "divider", "divider": {}}
    for prefix, kind in _HEADINGS:
        if stripped.startswith(prefix) and len(stripped) > len(prefix):
            return _text_block(kind, stripped[len(prefix) : _TEXT_LIMIT])
    if stripped.startswith(("- ", "* ")):
        return _text_block("bulleted_list_item", stripped[2:_TEXT_LIMIT])
    if _NUMBERED_RE.match(stripped):
        return _text_block("numbered_list_item", _NUMBERED_RE.sub("", stripped)[:_TEXT_LIMIT])
    if stripped.startswith("> "):
        return _text_block("quote", stripped[2:_TEXT_LIMIT])
    return None


def _markdown_to_blocks(content: str) -> list[dict[str, Any]]:
    """Convert simple Markdown to at most 100 Notion blocks."""
    blocks: list[dict[str, Any]] = []
    paragraph: list[str] = []
    # The lines of the open code fence, or None outside one.
    code: list[str] | None = None

    for line in content.split("\n"):
        stripped = line.strip()

        if code is not None:
            if stripped.startswith("```"):
                blocks.extend(_code_blocks("\n".join(code), at_least_one=True))
                code = None
            else:
                code.append(line)
            continue

        if stripped.startswith("```"):
            _flush_paragraph(paragraph, blocks)
            code = []
            continue

        if not stripped:
            _flush_paragraph(paragraph, blocks)
            continue

        block = _line_block(stripped)
        if block is None:
            paragraph.append(stripped)
            continue
        _flush_paragraph(paragraph, blocks)
        blocks.append(block)

    _flush_paragraph(paragraph, blocks)

    if code:
        blocks.extend(_code_blocks("\n".join(code), at_least_one=False))

    return blocks[:100]


class NotionPages(NotionService):
    """Create, read, append to, and archive Notion pages."""

    def create_page(self, parent_id: str, parent_type: str, title: str, content: str) -> str:
        """Creates a new Notion page within a specific database or page.

        Automatically converts simple text into a Notion paragraph block to shield the LLM
        from complex JSON.
        """
        if parent_type.lower() == "page":
            parent = {"page_id": parent_id}
            properties = {"title": {"title": [{"text": {"content": title}}]}}
        else:
            parent = {"database_id": parent_id}
            properties = {"Name": {"title": [{"text": {"content": title}}]}}

        blocks = self._parse_markdown_to_blocks(content)

        payload = {"parent": parent, "properties": properties, "children": blocks}

        try:
            res = self._post("/pages", json_data=payload)
            return f"Successfully created page '{title}'. Link: {res.get('url')}"
        except Exception as e:  # noqa: BLE001 - the tool reports the failure to the model
            return f"Failed to create Notion page: {e!s}"

    def _parse_markdown_to_blocks(self, content: str) -> list[dict[str, Any]]:
        return _markdown_to_blocks(content)

    def read_page_blocks(self, page_id: str) -> str:
        """Reads the blocks (content) of a specific Notion page and converts it to readable text.

        Also lists child pages and databases. Follows Notion pagination.
        """
        try:
            blocks: list[dict[str, Any]] = []
            params: dict[str, Any] = {}
            while True:
                res = self._get(f"/blocks/{page_id}/children", params=params or None)
                blocks.extend(res.get("results", []))
                if not res.get("has_more"):
                    break
                params = {"start_cursor": res["next_cursor"]}

            text_content = []
            for block in blocks:
                b_type = block.get("type")

                if b_type == "child_page":
                    title = block.get("child_page", {}).get("title", "Untitled")
                    text_content.append(f"[CHILD PAGE] {title} (ID: {block['id']})")
                    continue
                if b_type == "child_database":
                    title = block.get("child_database", {}).get("title", "Untitled")
                    text_content.append(f"[CHILD DATABASE] {title} (ID: {block['id']})")
                    continue

                if b_type and b_type in block:
                    rich_text = block[b_type].get("rich_text", [])
                    line = "".join([rt.get("plain_text", "") for rt in rich_text])
                    if line.strip():
                        text_content.append(line)

            return (
                "\n".join(text_content)
                if text_content
                else "Page is empty or contains unsupported block types."
            )
        except Exception as e:  # noqa: BLE001 - the tool reports the failure to the model
            return f"Failed to read Notion page: {e!s}"

    def append_to_page(self, page_id: str, content: str) -> str:
        """Appends markdown content to an existing Notion page."""
        blocks = self._parse_markdown_to_blocks(content)

        payload = {"children": blocks}

        try:
            self._patch(f"/blocks/{page_id}/children", json_data=payload)
            return f"Successfully appended content to page ID: {page_id}"
        except Exception as e:  # noqa: BLE001 - the tool reports the failure to the model
            return f"Failed to append to Notion page: {e!s}"

    def archive_page(self, page_id: str) -> str:
        """Archives (deletes) a Notion page."""
        payload = {"archived": True}

        try:
            self._patch(f"/pages/{page_id}", json_data=payload)
            return f"Successfully archived page ID: {page_id}"
        except Exception as e:  # noqa: BLE001 - the tool reports the failure to the model
            return f"Failed to archive Notion page: {e!s}"

    def register_tools(self, registry: ToolRegistry) -> None:
        registry.register(
            {
                "name": "notion_create_page",
                "description": "Create a new page in a Notion database or as a sub-page of "
                "another page. Use this to save notes, action items, or research.",
                "input_schema": {
                    "type": "object",
                    "properties": {
                        "parent_id": {
                            "type": "string",
                            "description": "The UUID of the parent (either a page ID or "
                            "database ID).",
                        },
                        "parent_type": {
                            "type": "string",
                            "enum": ["page", "database"],
                            "description": "Specify whether the parent_id belongs to a 'page' or "
                            "a 'database'. If creating a page inside another page, use 'page'.",
                        },
                        "title": {"type": "string", "description": "The title of the page."},
                        "content": {
                            "type": "string",
                            "description": "The text content to place inside the page.",
                        },
                    },
                    "required": ["parent_id", "parent_type", "title", "content"],
                },
            },
            self.create_page,
        )

        registry.register(
            {
                "name": "notion_read_page",
                "description": "Read the text content of a specific Notion page using its ID.",
                "input_schema": {
                    "type": "object",
                    "properties": {
                        "page_id": {
                            "type": "string",
                            "description": "The UUID of the Notion page to read.",
                        }
                    },
                    "required": ["page_id"],
                },
            },
            self.read_page_blocks,
        )

        registry.register(
            {
                "name": "notion_append_to_page",
                "description": "Append markdown text to the bottom of an existing Notion page.",
                "input_schema": {
                    "type": "object",
                    "properties": {
                        "page_id": {
                            "type": "string",
                            "description": "The UUID of the Notion page to update.",
                        },
                        "content": {"type": "string", "description": "The text content to append."},
                    },
                    "required": ["page_id", "content"],
                },
            },
            self.append_to_page,
        )

        registry.register(
            {
                "name": "notion_archive_page",
                "description": "Archive (delete) a Notion page.",
                "input_schema": {
                    "type": "object",
                    "properties": {
                        "page_id": {
                            "type": "string",
                            "description": "The UUID of the Notion page to archive.",
                        }
                    },
                    "required": ["page_id"],
                },
            },
            self.archive_page,
        )
