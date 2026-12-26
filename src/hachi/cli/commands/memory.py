"""Memory command group: inspect and manage the agent's long-term memory.

Each command opens the backend ``[memory]`` configures, as a session does: the
``.og`` memory files on ``sqlite`` and ``fts5_only``.
"""

from __future__ import annotations

import dataclasses
import json
from textwrap import shorten
from typing import TYPE_CHECKING

import typer
from rich.console import Console
from rich.markup import escape

from hachi.core.errors import HachiError

if TYPE_CHECKING:
    from hachi.core.memory import MemoryProvider, Profile
    from hachi.core.runtime.forgetting import Forgotten

console = Console()

memory_app = typer.Typer(help="Inspect and manage the agent's long-term memory.")

_PROFILES: dict[str, Profile] = {"user": "user", "agent": "agent"}


def _open_memory() -> MemoryProvider:
    """Open the configured memory backend (BB-152)."""
    from hachi.core.config import load_effective_config
    from hachi.core.memory import open_memory

    return open_memory(load_effective_config().memory)


@memory_app.command("search")
def memory_search(
    query: str = typer.Argument(..., help="Natural-language query to search memory for."),
    top_k: int = typer.Option(5, "--top-k", "-k", help="Max number of results."),
    profile: bool = typer.Option(
        False, "--profile", help="Search the user_profile collection instead of core memory."
    ),
    as_json: bool = typer.Option(False, "--json", help="Emit results as JSON."),
) -> None:
    """Search long-term memory from the terminal.

    Searches the workspace facts by default (what the agent has learned about the
    workspace); --profile searches the bounded user profile (identity/prefs).
    """
    memory = _open_memory()
    rows = memory.search_profile(query, top_k) if profile else memory.search(query, top_k)
    scope = "user profile" if profile else "core memory"

    if as_json:
        print(json.dumps({"query": query, "scope": scope, "results": rows}, indent=2))
        return

    if not rows:
        console.print(f"[dim]No {scope} facts matched:[/dim] {query}")
        return
    console.print(f"[bold]{len(rows)}[/bold] {scope} match(es) for [cyan]{query}[/cyan]:")
    for row in rows:
        ts = row.get("timestamp", "")
        category = row.get("category", "")
        console.print(
            f"  [dim]{ts}[/dim] [magenta]{category}[/magenta]  {escape(row.get('raw_content', ''))}"
        )
        console.print(f"    [dim]id: {escape(row['id'])}[/dim]", soft_wrap=True)


@memory_app.command("download-model")
def memory_download_model() -> None:
    """Download the about 90 MB embedding model used by semantic memory.

    Run this once to opt in, or set ``memory.allow_embedding_download = true`` in
    ``settings.toml`` before starting Hachi.
    """
    from hachi.core.config import get_hachi_paths
    from hachi.core.memory import MINILM_NAME, EmbeddingError, download_minilm

    model_dir = get_hachi_paths().cache_dir / "models" / MINILM_NAME
    console.print(
        f"Downloading [bold]{MINILM_NAME}[/bold] (about 90 MB) to [cyan]{model_dir}[/cyan]..."
    )
    try:
        download_minilm(model_dir)
    except EmbeddingError as exc:
        console.print(f"[red]Couldn't download the embedding model:[/red] {escape(str(exc))}")
        raise typer.Exit(1) from exc
    console.print("[green]Embedding model ready.[/green]")


@memory_app.command("stats")
def memory_stats(
    as_json: bool = typer.Option(False, "--json", help="Emit counts as JSON."),
) -> None:
    """Show how many facts, profile entries, delegations, and blocked writes are stored."""
    stats = dataclasses.asdict(_open_memory().count_memory())

    if as_json:
        print(json.dumps(stats, indent=2))
        return

    console.print("[bold]Memory[/bold]")
    for name, count in stats.items():
        console.print(f"  {name:<16} [cyan]{count}[/cyan]")


@memory_app.command("add")
def memory_add(
    text: str = typer.Argument(..., help="Fact text to store."),
    to: str = typer.Option(
        "core",
        "--to",
        help="Collection to write to: core | user | agent",
    ),
    category: str = typer.Option(
        "",
        "--category",
        "-c",
        help=(
            "Category tag (core default: workspace_state; "
            "user default: preference; agent default: directive)."
        ),
    ),
    as_json: bool = typer.Option(False, "--json", help="Emit result as JSON."),
) -> None:
    """Add a fact directly to long-term memory.

    Examples::

        hachi memory add "The project uses PostgreSQL 15."
        hachi memory add "User prefers dark mode." --to user
        hachi memory add "Always cite sources." --to agent --category directive
    """
    defaults = {"core": "workspace_state", "user": "preference", "agent": "directive"}
    if to not in defaults:
        console.print(f"[red]Unknown collection:[/red] {to!r}. Choose core, user, or agent.")
        raise typer.Exit(1)

    cat = category or defaults[to]
    memory = _open_memory()
    try:
        if to == "core":
            fact_id = memory.upsert(text, cat)
        else:
            fact_id = memory.save_profile_fact(_PROFILES[to], text, cat)
    except (HachiError, OSError) as exc:
        console.print(f"[red]Couldn't save the fact:[/red] {escape(str(exc))}")
        raise typer.Exit(1) from exc

    if as_json:
        print(json.dumps({"id": fact_id, "collection": to, "category": cat}))
        return

    if fact_id.startswith("BLOCKED:"):
        console.print(f"[red]Blocked by memory guard:[/red] {fact_id}")
        raise typer.Exit(1)
    if fact_id == "LIMIT_REACHED":
        console.print(
            "[yellow]User profile is full.[/yellow] Remove facts with "
            "`hachi memory forget` before adding more."
        )
        raise typer.Exit(1)

    console.print(
        f"[green]Stored[/green] [dim]({to}/{cat})[/dim]  {escape(fact_id)}", soft_wrap=True
    )


@memory_app.command("forget")
def memory_forget(
    fact_id: str = typer.Argument(..., help="Fact ID returned by `memory search` or `memory add`."),
    from_: str = typer.Option(
        "core",
        "--from",
        help="Collection to delete from: core | user | agent",
    ),
    erase: bool = typer.Option(
        False, "--erase", help="Also erase the text of the messages the fact came from."
    ),
    as_json: bool = typer.Option(False, "--json", help="Emit result as JSON."),
) -> None:
    """Delete a fact from long-term memory by its ID.

    Hachi also stops using the messages that the fact came from. Their text stays in their
    conversations unless you add --erase.

    Run `hachi memory search <query>` to find the ID shown on each result.
    """
    from hachi.core.memory import profile_file
    from hachi.core.runtime.forgetting import forget_fact, open_stores

    if from_ not in {"core", *_PROFILES}:
        console.print(f"[red]Unknown collection:[/red] {from_!r}. Choose core, user, or agent.")
        raise typer.Exit(1)

    forgotten = None
    if from_ == "core" or fact_id.startswith(f"{profile_file(_PROFILES[from_])}:"):
        with open_stores(_open_memory()) as stores:
            forgotten = forget_fact(stores, fact_id, erase=erase)

    if as_json:
        found: dict[str, object] = {"deleted": forgotten is not None}
        found |= {"id": fact_id, "collection": from_}
        if forgotten and (still_saved := {**forgotten.same, **forgotten.left}):
            found["still_saved"] = still_saved
        found |= _count_unfound(forgotten)
        print(json.dumps(found))
        return

    if forgotten is None:
        console.print(f"[yellow]Not found:[/yellow] {fact_id!r} in {from_} collection.")
        raise typer.Exit(1)
    console.print(
        f"[green]Deleted[/green] {escape(fact_id)} from [dim]{from_}[/dim]", soft_wrap=True
    )
    for text in forgotten.copies:
        console.print(f"This fact said the same and is gone too: {escape(text)}", soft_wrap=True)
    if still_saved := {**forgotten.same, **forgotten.left}:
        console.print("These facts are still saved. Forget each one that also says it:")
        for name, text in still_saved.items():
            console.print(f"  {escape(f'{name}: {text}')}", soft_wrap=True)
    _say_unfound(forgotten)
    if forgotten.kept:
        console.print(
            f"Hachi no longer uses the {forgotten.kept} message(s) that say it, but you can"
            " still read them in their conversations."
            " Run `hachi memory erase-forgotten` to see them and erase their text."
        )


def _count_unfound(forgotten: Forgotten | None) -> dict[str, int]:
    if forgotten is None or not forgotten.unfound:
        return {}
    return {"unfound_messages": forgotten.unfound}


def _say_unfound(forgotten: Forgotten) -> None:
    if forgotten.unfound:
        console.print(
            f"{forgotten.unfound} message(s) that taught it were edited, and Hachi can't tell"
            " which entry of the interaction log holds them. Their text stays there until the"
            " log is cleaned. To remove it now, delete the conversation."
        )


@memory_app.command("erase-forgotten")
def memory_erase_forgotten(
    yes: bool = typer.Option(False, "--yes", "-y", help="Skip confirmation prompt."),
) -> None:
    """Erase the text of the messages behind facts that you made Hachi forget.

    The answers to those messages are erased too. This can't be undone.
    """
    from hachi.core.runtime.forgetting import erase_forgotten, open_stores

    with open_stores(_open_memory()) as stores:
        kept = stores.sessions.turns.read_forgotten()
        if not kept:
            console.print("No forgotten message has its text any more.")
            return
        for turn in kept:
            console.print(f"[dim]{turn.said_at.astimezone():%Y-%m-%d}[/dim]", end="  ")
            console.print(shorten(turn.text, 80), markup=False)
        if not yes and not typer.confirm(f"Erase the text of {len(kept)} message(s)?"):
            return
        console.print(f"[green]Erased[/green] {erase_forgotten(stores)} message(s).")


@memory_app.command("import")
def memory_import(
    file: str = typer.Argument(..., help="Path to the exported conversation file (JSON)."),
    format: str = typer.Option(
        "auto",
        "--format",
        "-f",
        help="Export format: chatgpt | gemini | hermes | auto (default: auto-detect).",
    ),
    no_memory: bool = typer.Option(
        False,
        "--no-memory",
        help="Skip writing summary facts to long-term memory (sessions are still imported).",
    ),
    dry_run: bool = typer.Option(
        False,
        "--dry-run",
        help="Parse and report what would be imported without writing anything.",
    ),
    as_json: bool = typer.Option(False, "--json", help="Emit result as JSON."),
) -> None:
    """Import conversation history from a ChatGPT, Gemini, or Hermes export file.

    After export, run:

    \b
    ChatGPT: download conversations.json from chatgpt.com > Settings > Data exports
    Gemini:  Google Takeout > Gemini > conversations.json
    Hermes:  any JSON file containing [{role, content}] turns

    Each conversation becomes a searchable session (visible in `hachi session list`)
    and a summary fact in long-term memory for semantic retrieval.
    """  # noqa: D301 (Click reads the backspace line as: keep the next lines as written)
    from pathlib import Path

    from hachi.core.memory import ImportResult, ingest, parse_file
    from hachi.core.sessions import SessionStore

    path = Path(file)
    if not path.exists():
        console.print(f"[red]File not found:[/red] {file}")
        raise typer.Exit(1)

    try:
        conversations, detected_format = parse_file(path, format=format)
    except (ValueError, json.JSONDecodeError) as exc:
        console.print(f"[red]Parse error:[/red] {escape(str(exc))}")
        raise typer.Exit(1) from exc

    if dry_run:
        result = ImportResult(
            format_detected=detected_format,
            conversations_parsed=len(conversations),
            sessions_created=0,
            memory_facts_added=0,
            skipped=sum(1 for c in conversations if not c.turns),
        )
        if as_json:
            print(
                json.dumps(
                    {
                        "dry_run": True,
                        "format": detected_format,
                        "conversations_found": result.conversations_parsed,
                        "would_import": result.conversations_parsed - result.skipped,
                        "skipped_empty": result.skipped,
                    }
                )
            )
        else:
            console.print(
                f"[cyan]Dry run[/cyan]. Detected format: [bold]{detected_format}[/bold]\n"
                f"  Found {result.conversations_parsed} conversation(s), "
                f"{result.skipped} empty (would skip).\n"
                f"  Would create {result.conversations_parsed - result.skipped} session(s) "
                f"and memory facts."
            )
        return

    store = SessionStore()
    memory = None if no_memory else _open_memory()
    try:
        result = ingest(conversations, store, memory, model_label=f"import:{detected_format}")
    finally:
        store.shutdown()

    result.format_detected = detected_format

    if as_json:
        print(
            json.dumps(
                {
                    "format": result.format_detected,
                    "conversations_parsed": result.conversations_parsed,
                    "sessions_created": result.sessions_created,
                    "memory_facts_added": result.memory_facts_added,
                    "skipped": result.skipped,
                }
            )
        )
        return

    console.print(
        f"[green]Import complete[/green]. Format: [bold]{result.format_detected}[/bold]\n"
        f"  Parsed:  {result.conversations_parsed} conversation(s)\n"
        f"  Created: {result.sessions_created} session(s)\n"
        f"  Memory:  {result.memory_facts_added} fact(s) added\n"
        f"  Skipped: {result.skipped} empty conversation(s)"
    )
