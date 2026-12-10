"""Notion databases service.

Handles querying and searching across Notion databases.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from hachi.integrations.notion.service import NotionService

if TYPE_CHECKING:
    from hachi.core.agent import ToolRegistry

_SEARCH_PAGE_SIZE = 20


def _item_title(item: dict[str, Any]) -> str:
    """Return the text of a page or database's title property, or ``Untitled``."""
    if "properties" in item:
        props = item["properties"]
        # Finding the title property (it's the only one with type='title')
        for val in props.values():
            if val.get("type") == "title":
                title_arr = val.get("title", [])
                if title_arr:
                    return "".join([t.get("plain_text", "") for t in title_arr])
    return "Untitled"


class NotionDatabases(NotionService):
    """Search the workspace and list the pages in a database."""

    def search_workspace(self, query: str) -> str:
        """Performs a global search across the entire connected Notion workspace.

        Follows Notion's ``next_cursor``/``has_more`` pagination so all matching results are
        returned rather than being silently capped at the first page of 20.
        """
        payload: dict[str, Any] = {"query": query, "page_size": _SEARCH_PAGE_SIZE}
        all_results: list[dict[str, Any]] = []

        try:
            while True:
                res = self._post("/search", json_data=payload)
                all_results.extend(res.get("results", []))
                if not res.get("has_more"):
                    break
                payload = {
                    "query": query,
                    "page_size": _SEARCH_PAGE_SIZE,
                    "start_cursor": res["next_cursor"],
                }

            if not all_results:
                return f"No results found in Notion for query: '{query}'"

            formatted = []
            for item in all_results:
                item_id = item.get("id")
                item_type = item.get("object") or "unknown"
                url = item.get("url")

                # Extract title based on whether it's a page or database
                title = _item_title(item)

                formatted.append(f"[{item_type.upper()}] {title}\nID: {item_id}\nURL: {url}")

            return "\n\n".join(formatted)
        except Exception as e:  # noqa: BLE001 - the tool reports the failure to the model
            return f"Failed to search Notion workspace: {e!s}"

    def query_database(self, database_id: str) -> str:
        """Queries a database to list its pages (follows Notion pagination)."""
        try:
            all_results: list[dict[str, Any]] = []
            payload: dict[str, Any] = {}
            while True:
                res = self._post(f"/databases/{database_id}/query", json_data=payload)
                all_results.extend(res.get("results", []))
                if not res.get("has_more"):
                    break
                payload = {"start_cursor": res["next_cursor"]}

            if not all_results:
                return "Database is empty."

            formatted = []
            for item in all_results:
                item_id = item.get("id")
                title = _item_title(item)
                formatted.append(f"- {title} (ID: {item_id})")

            return "\n".join(formatted)
        except Exception as e:  # noqa: BLE001 - the tool reports the failure to the model
            return f"Failed to query database: {e!s}"

    def register_tools(self, registry: ToolRegistry) -> None:
        registry.register(
            {
                "name": "notion_search_workspace",
                "description": "Perform a global text search across the entire Notion workspace "
                "to find pages or databases.",
                "input_schema": {
                    "type": "object",
                    "properties": {
                        "query": {"type": "string", "description": "The search term to look for."}
                    },
                    "required": ["query"],
                },
            },
            self.search_workspace,
        )

        registry.register(
            {
                "name": "notion_query_database",
                "description": "Query a Notion database to list all the pages (documents) "
                "inside it.",
                "input_schema": {
                    "type": "object",
                    "properties": {
                        "database_id": {
                            "type": "string",
                            "description": "The UUID of the Notion database to query.",
                        }
                    },
                    "required": ["database_id"],
                },
            },
            self.query_database,
        )
