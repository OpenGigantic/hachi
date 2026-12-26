"""Close the agent loops that a test leaves open.

The tool threads of an open loop stay until Python ends. When a later test in the same process
ends a chat, Hachi finds them and says that a tool is still running.
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from functools import wraps
from typing import Any


@contextmanager
def closed_loops() -> Iterator[None]:
    """Shut down each agent loop that the code inside creates."""
    from hachi.core.agent import ExecutionLoop

    create = ExecutionLoop.__init__
    loops: list[ExecutionLoop] = []

    @wraps(create)
    def create_and_note(self: ExecutionLoop, *args: Any, **kwargs: Any) -> None:
        create(self, *args, **kwargs)
        loops.append(self)

    ExecutionLoop.__init__ = create_and_note  # type: ignore[method-assign]
    try:
        yield
    finally:
        ExecutionLoop.__init__ = create  # type: ignore[method-assign]
        for loop in loops:
            loop.shutdown(wait=False)
