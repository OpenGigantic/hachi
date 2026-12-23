"""Transient-error-tolerant SQLite connection setup for SessionStore."""

from __future__ import annotations

import logging
import sqlite3
import time
from pathlib import Path
from typing import TYPE_CHECKING

from hachi.core.storage import file_lock

if TYPE_CHECKING:
    from collections.abc import Callable

logger = logging.getLogger(__name__)

_TRANSIENT_OPEN_ERRORS = ("disk i/o error", "database is locked")
DEFAULT_OPEN_ATTEMPTS = 10
DEFAULT_OPEN_RETRY_DELAY_S = 0.05


def is_transient_open_error(exc: BaseException) -> bool:
    """Return whether *exc* is a retryable SQLite open error.

    Args:
        exc: Exception raised while opening or initializing the connection.

    Returns:
        True for a transient ``OperationalError``, otherwise False.
    """
    if not isinstance(exc, sqlite3.OperationalError):
        return False
    message = str(exc).lower()
    return any(token in message for token in _TRANSIENT_OPEN_ERRORS)


def open_connection(
    db_path: str,
    initialize: Callable[[sqlite3.Connection], None],
    *,
    attempts: int = DEFAULT_OPEN_ATTEMPTS,
    retry_delay_s: float = DEFAULT_OPEN_RETRY_DELAY_S,
) -> sqlite3.Connection:
    """Open and initialize *db_path*, retrying transient SQLite failures.

    The connection, PRAGMAs, and *initialize* callback run inside the retry
    block. *initialize* must be idempotent because a retry repeats it.

    Args:
        db_path: Database path to open.
        initialize: Callback that prepares the open connection before it is
            returned.
        attempts: Maximum number of open attempts.
        retry_delay_s: Base delay for linear backoff between attempts.

    Returns:
        An open, initialized :class:`sqlite3.Connection`.

    Raises:
        BaseException: The last error from a failed attempt.
    """
    for attempt in range(attempts):
        conn: sqlite3.Connection | None = None
        try:
            conn = sqlite3.connect(db_path, check_same_thread=False)
            conn.row_factory = sqlite3.Row
            with file_lock(Path(db_path)):  # Another process may be creating it now (BB-394).
                conn.execute("PRAGMA foreign_keys=ON")
                conn.execute("PRAGMA journal_mode=WAL")
                conn.execute("PRAGMA synchronous=NORMAL")
                # Wait up to 5s for a competing writer instead of immediately raising
                # "database is locked": multiple sessions open separate connections to
                # the same sessions.db.
                conn.execute("PRAGMA busy_timeout=5000")
                initialize(conn)
            return conn
        except BaseException as exc:
            if conn is not None:
                conn.close()
            if not is_transient_open_error(exc) or attempt == attempts - 1:
                raise
            logger.warning(
                "Transient error opening %s (attempt %d/%d): %s",
                db_path,
                attempt + 1,
                attempts,
                exc,
            )
            time.sleep(retry_delay_s * (attempt + 1))
    raise AssertionError("unreachable")
