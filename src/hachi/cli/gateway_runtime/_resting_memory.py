"""The long-term memory while no conversation is open."""

from __future__ import annotations

import threading
from typing import TYPE_CHECKING

from hachi.core.config import load_effective_config
from hachi.core.memory import effective_backend, open_memory

if TYPE_CHECKING:
    from hachi.core.config import MemorySettings
    from hachi.core.memory import MemoryProvider


class RestingMemory:
    """Opens the memory files for requests that come before the first conversation.

    The conversations that start later have a provider of their own over the same files and
    the same index, so both see every change.
    """

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._settings: MemorySettings | None = None
        self._provider: MemoryProvider | None = None

    def open(self) -> MemoryProvider | None:
        """Return the memory in the settings, or None if it lives only in a conversation.

        It stays open, because opening it reads all memory files and builds the index again.
        """
        settings = load_effective_config().memory
        with self._lock:
            if settings != self._settings:
                has_files = effective_backend(settings) != "in_memory"
                self._provider = open_memory(settings) if has_files else None
                self._settings = settings
            return self._provider

    def close(self) -> None:
        """Let go of the memory and its embedding model. The next use opens it again."""
        with self._lock:
            self._settings = self._provider = None
