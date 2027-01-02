"""Commands that start the assistant: one task, the cockpit, or the Rich REPL."""

from __future__ import annotations

import sys

import typer
from rich.console import Console

from hachi.cli.launch import _launch_assistant, _run_once, _run_repl

console = Console()
errors = Console(stderr=True)


def run(  # noqa: PLR0913 - Typer exposes CLI flags as flat parameters
    prompt: str | None = typer.Argument(
        None,
        help="One-shot task text. With this (or --once) Hachi runs a single turn, "
        "prints the reply, and exits without opening the TUI. Quote multi-word prompts.",
    ),
    once: bool = typer.Option(
        False,
        "--once",
        help="Run a single turn and exit instead of opening the TUI. Reads the "
        "prompt from the argument, or from stdin when piped.",
    ),
    repl: bool = typer.Option(
        False,
        "--repl",
        help="Launch the legacy Rich REPL instead of the Textual TUI.",
    ),
    resume: bool = typer.Option(
        False,
        "--resume",
        "-r",
        help="Pick a past session to resume (full context reload).",
    ),
    continue_latest: bool = typer.Option(
        False,
        "--continue",
        "-c",
        help="Resume the most recent session.",
    ),
    session_id: str | None = typer.Option(
        None,
        "--session",
        help="Run the task in this conversation. `hachi session list` shows the full ids.",
    ),
) -> None:
    """Start Hachi.

    Default: Textual TUI.
    One-shot: ``hachi run --once "your task"`` (or pipe a prompt via stdin) runs a
    single turn, prints the reply, and exits without the TUI. Useful in scripts and CI.
    It starts a new conversation, unless --session names an earlier one.
    Fallback: pass --repl for the legacy terminal REPL.

    Exit status of a one-shot run: 0 when the task is finished, 1 when it failed, 2 for
    wrong usage, and 3 when Hachi stopped before the task was finished, such as at a
    spending or step limit. The reply goes to stdout, and everything else to stderr.
    """
    # --resume / --continue are no-argument session pickers; a stray token after
    # them (e.g. the old `hachi run --resume <id>` form) now binds to `prompt`, so
    # reject that combination explicitly instead of silently running a one-shot.
    if (resume or continue_latest) and prompt is not None:
        console.print(
            "[bold red]Error:[/] --resume/--continue take no argument. Use them "
            'alone to pick a session, or `hachi run --once "your task"` for a '
            "one-shot run."
        )
        raise typer.Exit(2)

    if session_id is not None and (resume or continue_latest or not (once or prompt)):
        errors.print(
            "[bold red]Error:[/] --session needs a task, and it doesn't go with --resume or "
            '--continue. Run `hachi run --once "your task" --session ID`.'
        )
        raise typer.Exit(2)

    # One-shot: an explicit --once, or any positional prompt, means "single turn,
    # no TUI". --once with no argument reads the prompt from stdin when piped.
    if once or prompt is not None:
        text = (prompt or "").strip()
        if not text and once and not sys.stdin.isatty():
            text = sys.stdin.read().strip()
        if not text:
            console.print(
                "[bold red]Error:[/] one-shot mode needs a prompt. Pass it as an "
                'argument (hachi run --once "your task") or pipe it via stdin.'
            )
            raise typer.Exit(2)
        _run_once(text, session_id)
        return

    _launch_assistant(repl=repl, resume=resume, continue_latest=continue_latest)


def cockpit(
    base_url: str | None = typer.Option(
        None,
        "--base-url",
        envvar="HACHI_GATEWAY_URL",
        help="Gateway base URL (e.g. http://127.0.0.1:8787). Falls back to $HACHI_GATEWAY_URL.",
    ),
    demo: bool = typer.Option(
        False, "--demo", help="Show sample data instead of connecting to a gateway."
    ),
    token: str | None = typer.Option(
        None,
        "--token",
        envvar="HACHI_GATEWAY_TOKEN",
        help="Bearer token for the gateway. Falls back to $HACHI_GATEWAY_TOKEN.",
    ),
) -> None:
    """Launch the Hachi Cockpit, the REST-only terminal UI.

    Talks to a running ``hachi gateway`` over HTTP at ``--base-url`` (or
    ``$HACHI_GATEWAY_URL``). With ``--demo`` it shows sample data instead.
    ``hachi run`` opens the same cockpit and starts its own gateway.
    """
    if not (base_url or demo):
        console.print(
            "The cockpit needs a gateway to connect to. Start Hachi with `hachi run`, "
            "name a running gateway with --base-url, or look around with --demo."
        )
        raise typer.Exit(2)

    # Lazy import: the cockpit is a self-contained REST-only surface and must not
    # pull the in-process agent stack into CLI startup.
    from hachi.tui.cockpit.app import CockpitApp

    CockpitApp(base_url=None if demo else base_url, token=token).run()


def run_repl_command() -> None:
    """Launch the compatibility Rich REPL explicitly."""
    _run_repl()


def register(app: typer.Typer) -> None:
    """Add the run commands to the CLI app."""
    app.command()(run)
    app.command("cockpit")(cockpit)
    app.command("run-repl")(run_repl_command)
