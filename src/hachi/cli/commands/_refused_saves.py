"""End a command with one sentence when no store takes a key."""

from __future__ import annotations

from contextlib import contextmanager
from typing import TYPE_CHECKING

import typer

if TYPE_CHECKING:
    from collections.abc import Iterator

    from rich.console import Console


@contextmanager
def explaining_refused_saves(console: Console) -> Iterator[None]:
    """Print why a key wasn't saved inside this block, and end the command with status 1."""
    try:
        yield
    except RuntimeError as exc:  # The stores raise it, with what the user can do.
        console.print(f"Error: Nothing was saved. {exc}", style="red", markup=False, soft_wrap=True)
        raise typer.Exit(1) from exc
