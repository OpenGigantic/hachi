"""Give the model one more try when its thinking left no room for an answer."""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING, Any

from hachi.core.llm import reached_token_limit

if TYPE_CHECKING:
    from hachi.core.llm import LLMResponse

logger = logging.getLogger(__name__)

_NOTE = (
    "One of your tries in this turn ended without an answer, because your thinking left no room "
    "for one. Think only briefly now. Don't write out rows, lists, or files while you think: call "
    "a tool that does the work, or write them straight into the answer."
)


class AnswerRoom:
    """Keeps for one turn whether the model already got another try."""

    def __init__(self) -> None:
        self._ran_out = False

    def allows_another_try(self, response: LLMResponse) -> bool:
        """Return whether the call that gave an empty *response* is worth repeating."""
        if self._ran_out or not reached_token_limit(response):
            return False
        logger.warning("The thinking left no room for an answer; asking the model once more")
        self._ran_out = True
        return True

    def add_note(self, request: dict[str, Any]) -> None:
        """Tell the model in the *request* why it is asked again, outside of the cached part."""
        if not self._ran_out:
            return
        place = "dynamic_system" if "dynamic_system" in request else "system_prompt"
        request[place] = f"{request[place]}\n\n{_NOTE}"
