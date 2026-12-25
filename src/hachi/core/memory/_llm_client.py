"""The model client for background memory work, such as fact extraction."""

from __future__ import annotations

import logging

from hachi.core.llm import (
    BackgroundModelError,
    BaseLLMClient,
    Capability,
    load_background_client,
)

logger = logging.getLogger(__name__)


def get_llm_client(provider_id: str = "") -> BaseLLMClient | None:
    """Build the client for background memory work from the user's settings (BB-1350).

    Args:
        provider_id: The id of the provider that the conversation used, from
            ``identify_provider``. An empty id accepts the configured provider.

    Returns:
        A new client, which the caller closes, or None when the configured provider can't
        take the call. A warning says why.
    """
    try:
        return load_background_client(Capability.COMPACTION, provider_id)
    except BackgroundModelError as exc:
        logger.warning(
            "No text was sent to a model for memory: %s.",
            exc.detail,
            extra={"activity": f"Memory was not updated: {exc.detail}"},
        )
        return None
