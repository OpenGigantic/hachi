"""Cancellation propagation, stream generator cleanup, and sub-agent client unwrapping."""

from __future__ import annotations

import contextlib
import threading
import time
from typing import TYPE_CHECKING, Any, Protocol

from hachi.core.llm import AnthropicClient, BaseLLMClient, OpenAICompatibleClient, create_llm_client

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator
    from typing import TypeVar

    _StreamT = TypeVar("_StreamT")


class CancelToken(Protocol):
    """Minimal read-only cancellation signal interface."""

    def is_set(self) -> bool:
        """Return True when cancellation has been requested."""


class LinkedCancelEvent:
    """Local cancellation event that also observes a parent cancellation token.

    Calling ``clear()`` or ``set()`` only affects the local event so a child
    ``ExecutionLoop.run()`` can reset its own cancel flag at startup without ever
    clearing the parent's cancellation state (BB-371).
    """

    def __init__(self, *, parent: CancelToken | None = None) -> None:
        """Create a cancel event optionally linked to *parent*."""
        self._local = threading.Event()
        self._parent = parent

    def is_set(self) -> bool:
        """Return True when either this event or its parent token is set."""
        if self._local.is_set():
            return True
        return self._parent is not None and self._parent.is_set()

    def set(self) -> None:
        """Signal local cancellation without mutating the parent."""
        self._local.set()

    def clear(self) -> None:
        """Clear local cancellation state without clearing the parent."""
        self._local.clear()

    def wait(self, timeout: float | None = None) -> bool:
        """Block until local or parent cancellation fires, or *timeout* elapses."""
        if self._parent is None:
            return self._local.wait(timeout)
        deadline = None if timeout is None else time.monotonic() + max(0.0, timeout)
        while True:
            if self.is_set():
                return True
            if deadline is not None:
                remaining = deadline - time.monotonic()
                if remaining <= 0.0:
                    return self.is_set()
                slice_s = min(0.05, remaining)
            else:
                slice_s = 0.05
            if self._local.wait(slice_s):
                return True


def bind_cancel_event(cancel_event: CancelToken, *, link_parent: bool = False) -> CancelToken:
    """Return a parent-linked cancel event when *link_parent* is True, else *cancel_event*."""
    return LinkedCancelEvent(parent=cancel_event) if link_parent else cancel_event


def close_stream_generator(gen: object) -> None:
    """Explicitly close a streaming generator so HTTP streams never leak on abort."""
    close_fn: Callable[[], object] | None = getattr(gen, "close", None)
    if callable(close_fn):
        close_fn()


@contextlib.contextmanager
def closing_stream(gen: _StreamT) -> Iterator[_StreamT]:
    """Yield *gen* and always close it on exit, cancel, or timeout (BB-371)."""
    try:
        yield gen
    finally:
        close_stream_generator(gen)


def unwrap_llm_client(client: BaseLLMClient | None) -> BaseLLMClient | None:
    """Unwrap decorator clients such as ``ResilientClient`` to their concrete provider."""
    current: BaseLLMClient | None = client
    seen: set[int] = set()
    while current is not None and id(current) not in seen:
        seen.add(id(current))
        active = getattr(current, "_active_client", None)
        if isinstance(active, BaseLLMClient) and active is not current:
            current = active
            continue
        inner = getattr(current, "_inner", None)
        if isinstance(inner, BaseLLMClient) and inner is not current:
            current = inner
            continue
        break
    return current


def resolve_sub_agent_client(
    model: str,
    session_client: BaseLLMClient | None = None,
) -> BaseLLMClient:
    """Build a sub-agent LLM client matching *session_client*'s unwrapped provider."""
    concrete = unwrap_llm_client(session_client)
    if isinstance(concrete, OpenAICompatibleClient):
        if concrete.api_key:
            return OpenAICompatibleClient(
                base_url=concrete.base_url,
                model=model,
                api_key=concrete.api_key,
                max_tokens=4096,
            )
        provider_config: dict[str, Any] = {
            "kind": "openai-compatible",
            "model": model,
            "base_url": concrete.base_url,
            "api_key_env": None,
        }
        return create_llm_client(provider_config, max_tokens=4096)

    session_key: str | None = None
    if isinstance(concrete, AnthropicClient):
        raw_key = getattr(concrete, "api_key", None)
        if isinstance(raw_key, str):
            session_key = raw_key
    return AnthropicClient(api_key=session_key, model=model, max_tokens=4096)


def classify_sub_agent_status(result: str, *, incomplete_prefix: str) -> str:
    """Map an ``ExecutionLoop.run()`` return string to a ``SubAgentStatus`` value."""
    if result.startswith(incomplete_prefix):
        return "timeout"
    if result.startswith("[CANCELLED]"):
        return "error"
    return "success"
