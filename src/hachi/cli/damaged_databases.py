"""Says which of Hachi's databases is damaged, and moves it aside when the user asks."""

from __future__ import annotations

import sqlite3
from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path

import typer
from platformdirs import PlatformDirs
from rich.console import Console
from rich.text import Text

from hachi.core.config import get_hachi_paths
from hachi.core.storage import is_damage, is_damaged_database, set_aside_database

errors = Console(stderr=True)


@dataclass(frozen=True)
class HachiDatabase:
    """One of the databases that Hachi opens.

    Attributes:
        path: The file.
        holds: What the user loses sight of when it can't be read.
        needed: Whether a session can't start without it.
    """

    path: Path
    holds: str
    needed: bool = True


def find_damaged(*, thorough: bool = False) -> list[HachiDatabase]:
    """Return the damaged databases. Nothing is changed.

    The memory index isn't one of them, because Hachi builds it again by itself.

    Args:
        thorough: Read every page of each file, which takes longer for a large one.
    """
    paths = get_hachi_paths()
    # The job queue names its folder with an author, which only matters on Windows.
    jobs_folder = Path(PlatformDirs("hachi", "opengigantic").user_state_dir)
    databases = (
        HachiDatabase(paths.sessions_db, "your chats and what you spent today"),
        HachiDatabase(jobs_folder / "jobs.db", "background jobs"),
        HachiDatabase(paths.memory_records_db, "the memory changes that Hachi blocked"),
        HachiDatabase(paths.files_db, "the list of files attached to chats", needed=False),
        HachiDatabase(paths.data_dir / "runs.db", "paused tasks", needed=False),
        HachiDatabase(paths.channels_db, "which chat messages were handled", needed=False),
    )
    return [db for db in databases if is_damaged_database(db.path, thorough=thorough)]


def stop_if_database_damaged(*, thorough: bool = False) -> None:
    """Stop the start when a database that it needs is damaged, and warn about the others.

    Raises:
        typer.Exit: A session can't start.
    """
    damaged = find_damaged(thorough=thorough)
    if not damaged:
        return
    if any(db.needed for db in damaged):
        _report("Hachi can't start, because", damaged, style="red")
        raise typer.Exit(1)
    _report("Hachi is starting, but", damaged, style="yellow")


@contextmanager
def naming_damaged_databases() -> Iterator[None]:
    """Say which database is damaged when a command fails on one.

    Raises:
        typer.Exit: One of Hachi's databases is damaged.
    """
    try:
        yield
    except sqlite3.DatabaseError as exc:
        damaged = find_damaged(thorough=True) if is_damage(exc) else []
        if not damaged:
            raise
        _report("Hachi can't finish this command, because", damaged, style="red")
        raise typer.Exit(1) from None


def _report(opening: str, damaged: Sequence[HachiDatabase], *, style: str) -> None:
    subject = "this database is" if len(damaged) == 1 else "these databases are"
    lines = [f"{opening} {subject} damaged:", *describe(damaged), "Hachi didn't change anything."]
    lines.append(
        "Run hachi doctor --fix to move the damaged file aside and start with a new one. "
        "The damaged file stays in the same folder. If you have a backup, run "
        "hachi restore <backup folder> after that."
    )
    errors.print(Text("\n".join(lines), style=style), soft_wrap=True)


def describe(damaged: Sequence[HachiDatabase]) -> list[str]:
    """Return a line for each damaged database: the file, and what it holds."""
    return [f"  {db.path} ({db.holds})" for db in damaged]


def set_aside(damaged: Sequence[HachiDatabase]) -> list[str]:
    """Move each damaged database aside.

    Returns:
        A line for each file that says where it is now, or why it couldn't be moved.
    """
    lines = []
    for db in damaged:
        try:
            lines.append(f"Moved {db.path} to {set_aside_database(db.path)}")
        except OSError as exc:
            lines.append(f"Couldn't move {db.path}: {exc}. Stop Hachi everywhere, then try again.")
    return lines
