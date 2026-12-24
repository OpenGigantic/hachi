"""A stand-in for ``edit_saved_settings``, for tests that use settings of their own."""

from __future__ import annotations

from collections.abc import Callable, Iterator
from contextlib import AbstractContextManager, contextmanager
from typing import Any


def edits(
    config: Any, save: Callable[[Any], object] = lambda _config: None
) -> Callable[..., AbstractContextManager[Any]]:
    """Return a stand-in that hands out *config*, and calls *save* where the file is written.

    Like the real one, it doesn't save when the block raises an exception.
    """

    @contextmanager
    def _edit(*_args: object, **_kwargs: object) -> Iterator[Any]:
        yield config
        save(config)

    return _edit
