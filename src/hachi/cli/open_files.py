"""Let the gateway have enough files open for every chat."""

from __future__ import annotations

import logging
import sys

logger = logging.getLogger(__name__)

#: A chat that is open has about five files, and a gateway can have 100 chats.
_FILES_NEEDED = 4096


def allow_open_files() -> None:
    """Raise the number of files that this process may have open, if the system permits it.

    macOS gives a program 256 unless it asks for more, which was too few for 48 chats (BB-702).
    """
    if sys.platform == "win32":  # It has no such limit.
        return
    import resource

    allowed, most = resource.getrlimit(resource.RLIMIT_NOFILE)
    wanted = _FILES_NEEDED if most == resource.RLIM_INFINITY else min(_FILES_NEEDED, most)
    if allowed == resource.RLIM_INFINITY or allowed >= wanted:
        return
    try:
        resource.setrlimit(resource.RLIMIT_NOFILE, (wanted, most))
    except (ValueError, OSError):
        logger.warning("Hachi may have only %d files open, which is enough for few chats", allowed)
