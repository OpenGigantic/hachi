"""One request for an answer that any client of a fallback chain can send."""

from __future__ import annotations

from dataclasses import dataclass
from functools import partial
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from collections.abc import Callable, Generator

    from hachi.core.llm._client import BaseLLMClient, LLMResponse, Message


@dataclass(frozen=True)
class ModelRequest:
    """What ``BaseLLMClient.generate`` and ``generate_stream`` take, without the client."""

    messages: list[Message]
    system_prompt: str | None
    tools: list[dict[str, Any]] | None
    dynamic_system: str | None

    def ask(self, client: BaseLLMClient) -> Callable[[], LLMResponse]:
        """Return the call that gets the whole answer of *client* at once."""
        return partial(
            client.generate,
            messages=self.messages,
            system_prompt=self.system_prompt,
            tools=self.tools,
            dynamic_system=self.dynamic_system,
        )

    def stream(self, client: BaseLLMClient) -> Generator[str, None, LLMResponse]:
        """Return the answer of *client* in parts."""
        return client.generate_stream(
            messages=self.messages,
            system_prompt=self.system_prompt,
            tools=self.tools,
            dynamic_system=self.dynamic_system,
        )
