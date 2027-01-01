"""Notion pages service.

Handles creating, reading, and updating pages in the Notion workspace.
"""

from __future__ import annotations

import json
import re
from typing import TYPE_CHECKING, Any

from hachi.integrations.notion.service import NotionService

if TYPE_CHECKING:
    from collections.abc import Iterator

    from hachi.core.agent import ToolRegistry

# Notion's limits: 2,000 characters in one rich-text item, 100 such items in one block,
# and 100 blocks and 500 KB in one request.
_TEXT_LIMIT = 2000
_BLOCK_LIMIT = 100
_REQUEST_BYTES = 450_000
# 50 items, so that one block in any script stays below the size of a request.
_BLOCK_TEXT_LIMIT = 50 * _TEXT_LIMIT
_HEADINGS = (("# ", "heading_1"), ("## ", "heading_2"), ("### ", "heading_3"))
_NUMBERED_RE = re.compile(r"^\d+\.\s")


def _text_blocks(kind: str, text: str) -> list[dict[str, Any]]:
    """Return blocks of ``kind`` that hold ``text``: one, unless it is very long."""
    return [
        _text_block(kind, text[i : i + _BLOCK_TEXT_LIMIT])
        for i in range(0, max(1, len(text)), _BLOCK_TEXT_LIMIT)
    ]


def _batches(blocks: list[dict[str, Any]]) -> Iterator[list[dict[str, Any]]]:
    """Split blocks into groups that fit into one request each."""
    batch: list[dict[str, Any]] = []
    size = 0
    for block in blocks:
        block_size = len(json.dumps(block, ensure_ascii=False).encode())
        if batch and (len(batch) == _BLOCK_LIMIT or size + block_size > _REQUEST_BYTES):
            yield batch
            batch, size = [], 0
        batch.append(block)
        size += block_size
    if batch:
        yield batch


def _text_block(kind: str, text: str) -> dict[str, Any]:
    """Return a Notion block of ``kind`` holding ``text``."""
    return {
        "object": "block",
        "type": kind,
        kind: {
            "rich_text": [
                {"type": "text", "text": {"content": text[i : i + _TEXT_LIMIT]}}
                for i in range(0, max(1, len(text)), _TEXT_LIMIT)
            ]
        },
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


def _line_blocks(stripped: str) -> list[dict[str, Any]]:
    """Return the blocks a single Markdown line becomes, or none for paragraph text."""
    if stripped in ("---", "***"):
        return [{"object": "block", "type": "divider", "divider": {}}]
    for prefix, kind in _HEADINGS:
        if stripped.startswith(prefix) and len(stripped) > len(prefix):
            return _text_blocks(kind, stripped[len(prefix) :])
    if stripped.startswith(("- ", "* ")):
        return _text_blocks("bulleted_list_item", stripped[2:])
    if _NUMBERED_RE.match(stripped):
        return _text_blocks("numbered_list_item", _NUMBERED_RE.sub("", stripped))
    if stripped.startswith("> "):
        return _text_blocks("quote", stripped[2:])
    return []


def _markdown_to_blocks(content: str) -> list[dict[str, Any]]:
    """Convert simple Markdown to Notion blocks."""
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

        line_blocks = _line_blocks(stripped)
        if not line_blocks:
            paragraph.append(stripped)
            continue
        _flush_paragraph(paragraph, blocks)
        blocks.extend(line_blocks)

    _flush_paragraph(paragraph, blocks)

    if code:
        blocks.extend(_code_blocks("\n".join(code), at_least_one=False))

    return blocks


class NotionPages(NotionService):
    """Create, read, append to, and archive Notion pages."""

    def create_page(self, parent_id: str, parent_type: str, title: str, content: str) -> str:
        """Create a new Notion page within a database or page after approval.

        Automatically converts simple text into a Notion paragraph block to shield the LLM
        from complex JSON.
        """
        approved, reason = self.require_approval(
            action="notion_create_page",
            summary=f"Create Notion page '{title}' in {parent_type} {parent_id}",
            detail=content[:400],
        )
        if not approved:
            return f"Action not approved: {reason}"

        if parent_type.lower() == "page":
            parent = {"page_id": parent_id}
            properties = {"title": {"title": [{"text": {"content": title}}]}}
        else:
            parent = {"database_id": parent_id}
            # The title column can have any name, but its id is always "title".
            properties = {"title": {"title": [{"text": {"content": title}}]}}

        try:
            first, *rest = [*_batches(self._parse_markdown_to_blocks(content))] or [[]]
            payload = {"parent": parent, "properties": properties, "children": first}
            res = self._post("/pages", json_data=payload)
        except Exception as e:  # noqa: BLE001 - the tool reports the failure to the model
            return f"Failed to create Notion page: {e!s}"
        try:
            self._append_batches(str(res.get("id", "")), rest, done=len(first))
            return f"Successfully created page '{title}'. Link: {res.get('url')}"
        except Exception as e:  # noqa: BLE001 - the tool reports the failure to the model
            return f"Created page '{title}' ({res.get('url')}), but not all of its content: {e!s}"

    def _append_batches(
        self, page_id: str, batches: list[list[dict[str, Any]]], *, done: int = 0
    ) -> None:
        """Append batches of blocks to a page, one request each.

        Args:
            page_id: The page to append to.
            batches: The blocks that are still missing.
            done: How many blocks of the content the page already has.

        Raises:
            RuntimeError: Notion refused a request; the message says how many blocks went in.
        """
        total = done + sum(map(len, batches))
        for batch in batches:
            try:
                self._patch(f"/blocks/{page_id}/children", json_data={"children": batch})
            except Exception as exc:
                raise RuntimeError(f"{exc} ({done} of {total} blocks were added)") from exc
            done += len(batch)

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
        """Append Markdown content to an existing Notion page after approval."""
        approved, reason = self.require_approval(
            action="notion_append_to_page",
            summary=f"Append content to Notion page {page_id}",
            detail=content[:400],
        )
        if not approved:
            return f"Action not approved: {reason}"

        blocks = self._parse_markdown_to_blocks(content)

        try:
            self._append_batches(page_id, [*_batches(blocks)])
            return f"Successfully appended content to page ID: {page_id}"
        except Exception as e:  # noqa: BLE001 - the tool reports the failure to the model
            return f"Failed to append to Notion page: {e!s}"

    def archive_page(self, page_id: str) -> str:
        """Archive (delete) a Notion page after approval."""
        approved, reason = self.require_approval(
            action="notion_archive_page",
            summary=f"Archive Notion page {page_id}",
        )
        if not approved:
            return f"Action not approved: {reason}"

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
