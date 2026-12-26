"""End a command with one sentence when a key can't be saved or deleted, or a copy is left."""

from __future__ import annotations

from contextlib import contextmanager
from typing import TYPE_CHECKING

import typer

from hachi.core.security import KeyCopyLeftError, KeyStoreError, find_closed_stores

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator

    from rich.console import Console


@contextmanager
def explaining_refused_saves(console: Console) -> Iterator[None]:
    """Print why a key wasn't saved inside this block, and end the command with status 1."""
    with _ending_with(console, "Nothing was saved."):
        yield


def delete_key(console: Console, name: str, delete: Callable[[str], None], done: str) -> bool:
    """Delete *name*, print *done*, and say which other store may still hold a copy.

    Args:
        console: Where to print.
        name: The name of the key.
        delete: What deletes it.
        done: What to print when the key is gone, with Rich markup.

    Returns:
        Whether no store is known to hold a copy.

    Raises:
        typer.Exit: The key wasn't deleted, and the reason is printed.
    """
    left: KeyCopyLeftError | None = None
    with _ending_with(console, f"{name} wasn't deleted."):
        try:
            delete(name)
        except KeyCopyLeftError as exc:
            left = exc
    console.print(done)
    if left is None:
        return True
    console.print(f"Note: {left.detail}", style="yellow", markup=False, soft_wrap=True)
    return not left.is_certain


def print_closed_stores(console: Console, name: str) -> None:
    """Name each store that Hachi couldn't look in for a key that it didn't find."""
    for closed in find_closed_stores(name):
        note = f"Note: Hachi couldn't look in {closed.place}. {closed.advice}"
        console.print(note, style="yellow", markup=False, soft_wrap=True)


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
