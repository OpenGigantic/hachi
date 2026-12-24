"""Stops the turn of a woken task once somebody cancels the task."""

from __future__ import annotations

import logging
import sqlite3
import threading
from contextlib import contextmanager
from typing import TYPE_CHECKING

from hachi.core.llm import stoppable_by
from hachi.core.runtime.state import RunStatus

if TYPE_CHECKING:
    from collections.abc import Iterator

    from hachi.core.runtime.store import RunStateStore

logger = logging.getLogger(__name__)

_SECONDS_BETWEEN_LOOKS = 0.25


@contextmanager
def stop_when_canceled(store: RunStateStore, run_id: str) -> Iterator[None]:
    """Stop the turn inside this block when its run is canceled, in this process or another.

    Other turns of the same chat go on. A turn that still waits for one of them ends without
    asking the model.

    Args:
        store: The store that has the run. It must stay open for the whole block.
        run_id: The run that the turn carries on.
    """
    is_canceled, is_over = threading.Event(), threading.Event()

    def _look() -> None:
        while not is_over.wait(_SECONDS_BETWEEN_LOOKS):
            try:
                run = store.get(run_id)
            except sqlite3.Error:  # Another program can lock the database for a while.
                logger.debug("The state of the run %r can't be read now", run_id, exc_info=True)
                continue
            if run is None or run.status is RunStatus.CANCELLED:
                is_canceled.set()
                return

    watcher = threading.Thread(target=_look, name="canceled-run-watch", daemon=True)
    watcher.start()
    try:
        with stoppable_by(is_canceled):
            yield
    finally:
        is_over.set()
        watcher.join()
