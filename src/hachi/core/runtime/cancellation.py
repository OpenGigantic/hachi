"""Stops the turn of a woken task once somebody cancels the task."""

from __future__ import annotations

import logging
import sqlite3
import threading
from contextlib import contextmanager
from contextvars import ContextVar
from typing import TYPE_CHECKING

from hachi.core.llm import stoppable_by
from hachi.core.runtime.state import RunStatus

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator

    from hachi.core.runtime.store import RunStateStore

logger = logging.getLogger(__name__)

_SECONDS_BETWEEN_LOOKS = 0.25

_look: ContextVar[Callable[[], bool] | None] = ContextVar("hachi.canceled_task", default=None)


def is_task_canceled() -> bool:
    """Return whether this thread works for a woken task that somebody has canceled."""
    look = _look.get()
    return look is not None and look()


@contextmanager
def stop_when_canceled(store: RunStateStore, run_id: str) -> Iterator[None]:
    """Stop the turn inside this block when its run is canceled, in this process or another.

    Other turns of the same chat go on. A turn that still waits for one of them ends without
    asking the model.

    Args:
        store: The store that has the run. It must stay open for the whole block.
        run_id: The run that the turn carries on.
    """
    canceled, is_over = threading.Event(), threading.Event()

    def _is_canceled() -> bool:
        try:
            run = store.get(run_id)
        except sqlite3.Error:  # Another program can lock the database for a while.
            logger.debug("The state of the run %r can't be read now", run_id, exc_info=True)
            return False
        return run is None or run.status is RunStatus.CANCELLED

    def _watch() -> None:
        while not is_over.wait(_SECONDS_BETWEEN_LOOKS):
            if _is_canceled():
                canceled.set()
                return

    watcher = threading.Thread(target=_watch, name="canceled-run-watch", daemon=True)
    watcher.start()
    token = _look.set(_is_canceled)
    try:
        with stoppable_by(canceled):
            yield
    finally:
        _look.reset(token)
        is_over.set()
        watcher.join()
