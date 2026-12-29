"""Shorten a conversation after a provider rejects its prompt as too long (BB-1456)."""

from __future__ import annotations

from typing import TYPE_CHECKING

from hachi.core.llm import Message
from hachi.core.memory import _checkpoint, _history_window, _open_questions

if TYPE_CHECKING:
    import threading

_OVERFLOW_SUMMARY = "Earlier messages were shortened to fit the model's context window."


class OverflowCompactionMixin:
    """Adds aggressive history compaction for HTTP 400 context-overflow recovery."""

    _history: list[Message]
    _history_lock: threading.Lock
    _request: Message | None
    _client_owned_history: bool
    _skill_start_index: int
    _max_active_tokens: int

    def _find_safe_sliding_boundary(self, candidate_cut: int) -> int:
        raise NotImplementedError

    def force_compact_for_overflow(self) -> bool:
        """Replace the middle of the history with a checkpoint after a context overflow.

        Keeps the first exchange when it is small, the running request (BB-466), and the
        newest messages, and never separates a tool call from its result. A history owned
        by a client is left alone.

        Returns:
            True when the history was shortened, False when it could not be or is
            client-owned.
        """
        if self._client_owned_history or len(self._history) <= 2:
            return False
        history = self._history
        start = (
            _history_window.count_opening(history, self._max_active_tokens)
            if len(history) >= 6
            else 0
        )
        candidate = len(history) - 2
        cut = self._find_safe_sliding_boundary(candidate) if candidate > start else start
        if cut <= start:
            start = 0
            cut = self._find_safe_sliding_boundary(candidate)
        if cut <= start:
            return False
        request = [message for message in history[start:cut] if message is self._request]
        dropped = [message for message in history[start:cut] if message is not self._request]
        if not dropped:
            return False
        steps = _checkpoint.list_steps(dropped, _checkpoint.BRIEF, self._max_active_tokens // 2)
        checkpoint = Message(
            role="user",
            content=_checkpoint.write_checkpoint(_OVERFLOW_SUMMARY, steps),
        )
        compacted = _open_questions.place_checkpoint(
            history[:start], checkpoint, [*request, *history[cut:]]
        )
        if len(compacted) >= len(history) and not steps:
            return False
        with self._history_lock:
            self._history = compacted
        self._skill_start_index = min(self._skill_start_index, len(self._history))
        return True
