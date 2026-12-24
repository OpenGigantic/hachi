"""End a command with one sentence when a key can't be saved or deleted."""

from __future__ import annotations

from contextlib import contextmanager
from typing import TYPE_CHECKING

import typer

from hachi.core.security import KeyStoreError

if TYPE_CHECKING:
    from collections.abc import Iterator

    from rich.console import Console


@contextmanager
def explaining_refused_saves(console: Console) -> Iterator[None]:
    """Print why a key wasn't saved inside this block, and end the command with status 1."""
    with _ending_with(console, "Nothing was saved."):
        yield


@contextmanager
def explaining_refused_deletes(console: Console, name: str) -> Iterator[None]:
    """Print why *name* wasn't deleted inside this block, and end the command with status 1."""
    with _ending_with(console, f"{name} wasn't deleted."):
        yield


def end_with_reason(console: Console, outcome: str, exc: Exception) -> None:
    """Print *outcome* and why, and end the command with status 1."""
    why = exc.local_message if isinstance(exc, KeyStoreError) else str(exc)
    console.print(f"Error: {outcome} {why}", style="red", markup=False, soft_wrap=True)
    raise typer.Exit(1) from exc


@contextmanager
def _ending_with(console: Console, outcome: str) -> Iterator[None]:
    try:
        yield
    except RuntimeError as exc:  # The stores raise it, with what the user can do.
        end_with_reason(console, outcome, exc)
