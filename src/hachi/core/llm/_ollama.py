"""The client for Ollama, which must give a model enough room for what Hachi sends.

Ollama cuts a request that is longer than the model's context length, and tells only its
own log. The OpenAI-compatible interface that Hachi uses (ADR-0006) can't set that length.
So Hachi reads it before it sends a request, and says what to change when it is too small.
"""

from __future__ import annotations

import json
import logging
from typing import TYPE_CHECKING, Any

import httpx
from pydantic import BaseModel, ValidationError

from hachi.core.llm._client import Message, OpenAICompatibleClient
from hachi.core.llm._pictures import PICTURE_TOKENS, find_urls
from hachi.core.llm._provider_reply import ProviderReplyError

if TYPE_CHECKING:
    from collections.abc import Mapping

logger = logging.getLogger(__name__)

_BYTES_PER_TOKEN = 4
_ANSWER_TOKENS = 500  # The least room that an answer needs.
_ADVISED_LENGTH = 32_768


class _LoadedModel(BaseModel):
    name: str
    context_length: int | None = None  # Older versions of Ollama leave it out.


class _LoadedModels(BaseModel):
    models: list[_LoadedModel] = []


class _ModelDetails(BaseModel):
    model_info: dict[str, Any] = {}


class OllamaClient(OpenAICompatibleClient):
    """Sends a request to Ollama only when the model has room for all of it."""

    def __init__(self, headers: Mapping[str, str] | None, **options: Any) -> None:
        """Set up the client.

        Args:
            headers: Sent with every request, for a proxy in front of the server.
            **options: What :class:`OpenAICompatibleClient` takes.
        """
        super().__init__(**options)
        self._http.headers.update(headers or {})
        self._server = self.base_url.removesuffix("/v1")
        self._context_length: int | None = None

    def context_window(self) -> int | None:
        """Return how many tokens Ollama gives the model, or None when it doesn't say.

        Ollama decides that when it loads the model, so this loads it if necessary.
        """
        if self._context_length is None:
            self._context_length = self._read_context_length()
        return self._context_length

    def _build_request(
        self,
        messages: list[Message],
        system_prompt: str | None,
        tools: list[dict[str, Any]] | None,
        dynamic_system: str | None,
    ) -> tuple[dict[str, str], dict[str, Any]]:
        headers, payload = super()._build_request(messages, system_prompt, tools, dynamic_system)
        size = len(json.dumps(payload, ensure_ascii=False).encode("utf-8", "surrogatepass"))
        pictures = find_urls(payload["messages"])
        size -= sum(map(len, pictures))
        needed = size // _BYTES_PER_TOKEN + len(pictures) * PICTURE_TOKENS + _ANSWER_TOKENS
        length = self.context_window()
        if length is not None and needed > length:
            self._context_length = None  # The person may change it before the next message.
            raise ProviderReplyError(self._explain(length, needed))
        return headers, payload

    def _explain(self, length: int, needed: int) -> str:
        limit = self._read_model_limit()
        problem = (
            f"Ollama gives {self.model} room for {length:,} tokens, and this request needs "
            f"about {needed:,}."
        )
        if limit is not None and limit <= length:
            return f"{problem} The model accepts no more. Choose a model with a longer context."
        advised = min(limit or _ADVISED_LENGTH, _ADVISED_LENGTH)
        return (
            f"{problem} Set the context length to {advised:,} in the settings of the Ollama app, "
            f"or start the server with `OLLAMA_CONTEXT_LENGTH={advised} ollama serve`. "
            "Then send your message again."
        )

    def _read_context_length(self) -> int | None:
        try:
            loaded = self._find_loaded_model()
            if loaded is None:
                self._ask("POST", "/api/generate", {"model": self.model, "stream": False})
                loaded = self._find_loaded_model()
        except (httpx.HTTPError, ProviderReplyError, ValidationError):
            # The request itself comes next, and its failure says more.
            logger.debug("Ollama didn't report the context length", exc_info=True)
            return None
        return loaded.context_length if loaded is not None else None

    def _find_loaded_model(self) -> _LoadedModel | None:
        answer = _LoadedModels.model_validate_json(self._ask("GET", "/api/ps"))
        names = {self.model, f"{self.model}:latest"}
        return next((model for model in answer.models if model.name in names), None)

    def _read_model_limit(self) -> int | None:
        try:
            answer = self._ask("POST", "/api/show", {"model": self.model})
            info = _ModelDetails.model_validate_json(answer).model_info
        except (httpx.HTTPError, ProviderReplyError, ValidationError):
            logger.debug("Ollama didn't report the model's limit", exc_info=True)
            return None
        lengths = [value for name, value in info.items() if name.endswith(".context_length")]
        return next((length for length in lengths if isinstance(length, int)), None)

    def _ask(self, method: str, path: str, body: dict[str, Any] | None = None) -> bytes:
        headers = {"Authorization": f"Bearer {self.api_key}"} if self.api_key else {}
        answer = self._http.request(method, f"{self._server}{path}", headers=headers, json=body)
        return answer.raise_for_status().content
