"""Storage maintenance CLI command: prune expired SQLite data and reclaim disk space."""

from __future__ import annotations

import typer
from rich.console import Console
from rich.panel import Panel

from hachi.core.config import get_hachi_paths
from hachi.core.runtime.maintenance import run_storage_maintenance
from hachi.core.storage import MaintenancePolicy

console = Console()


def maintain(  # noqa: PLR0913 - Typer exposes CLI flags as flat parameters
    sessions_days: int = typer.Option(
        90,
        "--sessions-days",
        min=0,
        help="Delete sessions older than this many days (0 keeps all sessions).",
    ),
    runs_days: int = typer.Option(
        30,
        "--runs-days",
        min=0,
        help="Delete terminal runs older than this many days (0 disables).",
    ),
    dead_letter_days: int = typer.Option(
        14,
        "--dead-letter-days",
        min=0,
        help="Delete dead-letter jobs older than this many days (0 disables).",
    ),
    files_days: int = typer.Option(
        90,
        "--files-days",
        min=0,
        help="Delete uploaded files and aged orphan blobs older than this many days (0 disables).",
    ),
    no_vacuum: bool = typer.Option(
        False,
        "--no-vacuum",
        help="Checkpoint WAL files without running SQLite VACUUM.",
    ),
    yes: bool = typer.Option(
        False,
        "--yes",
        "-y",
        help="Skip the confirmation prompt before pruning expired records.",
    ),
) -> None:
    """Prune expired records across Hachi's SQLite stores and reclaim WAL/freelist space."""
    if not yes:
        confirmed = typer.confirm(
            "Prune expired sessions, terminal runs, dead-letter jobs, and old blobs?",
            default=False,
        )
        if not confirmed:
            console.print("[yellow]Maintenance cancelled.[/yellow]")
            raise typer.Exit(0)

    paths = get_hachi_paths()
    policy = MaintenancePolicy(
        sessions_retention_days=sessions_days,
        runs_retention_days=runs_days,
        dead_letter_retention_days=dead_letter_days,
        files_retention_days=files_days,
        checkpoint_wal=True,
        vacuum=not no_vacuum,
    )
    report = run_storage_maintenance(paths, policy)

    reclaimed_kb = report.bytes_reclaimed / 1024.0
    compacted_text = ", ".join(report.databases_compacted) or "(none)"
    console.print(
        Panel(
            f"Sessions pruned:        {report.sessions_pruned}\n"
            f"Terminal runs pruned:   {report.runs_pruned}\n"
            f"Dead-letter jobs:       {report.dead_letter_jobs_pruned}\n"
            f"Expired files pruned:   {report.files_pruned}\n"
            f"Orphan blobs removed:   {report.orphan_blobs_removed}\n"
            f"Databases compacted:    {compacted_text}\n"
            f"Disk space reclaimed:   {reclaimed_kb:.1f} KiB",
            title="hachi maintain",
            border_style="green",
        )
    )


def register(app: typer.Typer) -> None:
    """Register the ``maintain`` storage maintenance command on *app*."""
    app.command("maintain")(maintain)
