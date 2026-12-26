"""What fact extraction does when the user's model doesn't call tools."""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    import httpx

logger = logging.getLogger(__name__)


def refuses_tools(error: httpx.HTTPStatusError) -> bool:
    """Return whether a provider turned a request down because of its tools."""
    return error.response.is_client_error and "tool" in error.response.text.lower()


def report_no_tool_call(model: str) -> str:
    """Warn that *model* didn't call the extraction tool, and return the job's status."""
    logger.warning(
        "Nothing was remembered from this exchange, because %r did not call the tool that "
        "saves facts. If this repeats, the model may not support tool calls: name one that "
        "does in routing.capabilities.compaction.",
        model,
        extra={"activity": f"Memory was not updated: {model} did not call the memory tool"},
    )
    return "skipped:no_tool_call"
