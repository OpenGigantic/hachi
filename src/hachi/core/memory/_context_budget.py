"""Model-aware active context token budgeting and emergency overflow compaction."""

from __future__ import annotations

import functools
import json
import logging
from typing import TYPE_CHECKING, Any

from hachi.core.llm import BUNDLED_MODEL_DEFAULTS, Message, ModelRegistry

if TYPE_CHECKING:
    import threading
    from collections.abc import Callable

logger = logging.getLogger(__name__)

_DEFAULT_ACTIVE_TOKENS = 24_000
_MIN_ACTIVE_TOKENS = 4_000
_MAX_DERIVED_ACTIVE_TOKENS = 128_000
_MAX_OUTPUT_HEADROOM = 16_384
_HISTORY_SHARE = 0.65


@functools.lru_cache(maxsize=1)
def _bundled_context_windows() -> dict[str, int]:
    """Return a cached map of model id -> context_window from bundled descriptors."""
    windows: dict[str, int] = {
        desc.id.lower(): desc.context_window for desc in BUNDLED_MODEL_DEFAULTS
    }
    try:
        registry = ModelRegistry.build(None, None)
        for desc in registry.all():
            windows[desc.id.lower()] = desc.context_window
    except (OSError, ValueError):
        logger.debug("Falling back to BUNDLED_MODEL_DEFAULTS for context windows")
    return windows


def resolve_model_context_window(model: str | None) -> int | None:
    """Look up the context window size for *model* from bundled model descriptors."""
    if not model:
        return None
    normalized = model.strip().lower()
    if not normalized:
        return None
    windows = _bundled_context_windows()
    if normalized in windows:
        return windows[normalized]
    bare = normalized.split("/")[-1]
    if bare in windows:
        return windows[bare]
    for model_id, window in windows.items():
        if bare.startswith(model_id) or model_id.startswith(bare):
            return window
    return None


def estimate_overhead_tokens(
    system_prompt: str | None,
    dynamic_system: str | None,
    tools: list[dict[str, Any]] | None,
) -> tuple[int, int]:
    """Estimate (system_tokens, tool_tokens) using the ~4 chars/token heuristic."""
    system_chars = len(system_prompt or "") + len(dynamic_system or "")
    tool_chars = len(json.dumps(tools, default=str)) if tools else 0
    return system_chars // 4, tool_chars // 4


def compute_active_token_budget(
    *,
    model: str | None = None,
    context_window: int | None = None,
    system_tokens: int = 0,
    tool_tokens: int = 0,
    default_cap: int = _DEFAULT_ACTIVE_TOKENS,
) -> int:
    """Derive active history token budget from *context_window* minus prompt/tool overhead."""
    window = context_window if context_window is not None else resolve_model_context_window(model)
    if window is None or window <= 0:
        return default_cap
    output_headroom = min(_MAX_OUTPUT_HEADROOM, window // 5)
    overhead = max(0, system_tokens) + max(0, tool_tokens) + output_headroom
    available = max(_MIN_ACTIVE_TOKENS, window - overhead)
    derived = int(available * _HISTORY_SHARE)
    return max(_MIN_ACTIVE_TOKENS, min(_MAX_DERIVED_ACTIVE_TOKENS, derived))


def compact_history_for_overflow(
    history: list[Message],
    find_safe_cut: Callable[[int], int],
) -> list[Message] | None:
    """Aggressively compact *history* after an HTTP 400 context-overflow error (BB-373)."""
    if len(history) <= 2:
        return None

    keep_recent = min(2, max(1, len(history) // 3))
    candidate_cut = max(1, len(history) - keep_recent)
    safe_cut = find_safe_cut(candidate_cut)
    anchor_len = 2 if safe_cut > 2 else 0
    if safe_cut <= anchor_len:
        fallback_cut = find_safe_cut(len(history) - 1)
        if fallback_cut <= 0:
            return None
        safe_cut = fallback_cut
        anchor_len = 0

    dropped_count = safe_cut - anchor_len
    if dropped_count <= 0:
        return None

    # prose: off
    checkpoint = Message(
        role="user",
        content=(
            "[CONTEXT CHECKPOINT — REFERENCE ONLY, DO NOT RESPOND TO THIS]\n"
            f"Compacted {dropped_count} earlier messages to recover from a model context-length "
            "overflow. Continue answering the latest user request."
        ),
    )
    # prose: on
    compacted = [*history[:anchor_len], checkpoint, *history[safe_cut:]]
    return compacted if len(compacted) < len(history) else None


class ContextBudgetMixin:
    """Mixin adding model-aware token budgeting and overflow compaction to MemoryManager."""

    _history: list[Message]
    _history_lock: threading.Lock
    _max_active_tokens: int
    _has_explicit_token_budget: bool
    _skill_start_index: int

    def _find_safe_sliding_boundary(self, candidate_cut: int) -> int:
        raise NotImplementedError

    def configure_for_model(
        self,
        model: str | None,
        *,
        system_tokens: int = 0,
        tool_tokens: int = 0,
        context_window: int | None = None,
    ) -> int:
        """Derive active token budget from *model*'s context window unless explicitly pinned."""
        if self._has_explicit_token_budget:
            return self._max_active_tokens
        self._max_active_tokens = compute_active_token_budget(
            model=model,
            context_window=context_window,
            system_tokens=system_tokens,
            tool_tokens=tool_tokens,
            default_cap=_DEFAULT_ACTIVE_TOKENS,
        )
        return self._max_active_tokens

    def force_compact_for_overflow(self) -> bool:
        """Aggressively compact history after a provider context-overflow rejection (BB-373)."""
        compacted = compact_history_for_overflow(self._history, self._find_safe_sliding_boundary)
        if compacted is None:
            return False
        with self._history_lock:
            self._history = compacted
        self._skill_start_index = min(self._skill_start_index, len(self._history))
        return True
