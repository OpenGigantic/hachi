"""Start an agent session in the terminal: the Textual TUI, the Rich REPL, or one task."""

from __future__ import annotations

import json
import logging
import sqlite3
import threading
import time
from collections.abc import Callable
from typing import Any

import typer
from rich.console import Console
from rich.markdown import Markdown
from rich.markup import escape
from rich.panel import Panel
from rich.prompt import Prompt
from rich.rule import Rule
from rich.text import Text

from hachi.cli.chosen_conversation import ConversationUnavailableError, keep_conversation
from hachi.cli.damaged_databases import stop_if_database_damaged
from hachi.cli.first_run import (
    _apply_quick_setup_if_needed,
    _load_usable_settings,
    _pre_flight_check,
    _run_first_launch_setup,
)
from hachi.cli.gateway_runtime import forget_late_writes
from hachi.cli.gateway_server import (
    _resolve_gateway_auth_token,
    _start_gateway_server,
    _start_log_file,
)
from hachi.cli.run_status import TOOLS_RAN, RunStatus, explain, run_status
from hachi.cli.stop_signals import (
    finish_first,
    finish_turn_first,
    ignore_repeats,
    leave_with_the_terminal,
    stop_as_with_ctrl_c,
)
from hachi.cli.waiting_notice import WaitingNotice
from hachi.core.agent import (
    TOOL_THREAD_PREFIX,
    TurnOutcome,
    read_ending,
    turn_outcome,
    unquote_markers,
)
from hachi.core.config import ResolvedConfig, load_effective_config, permissions_in_force
from hachi.core.events import BUDGET_UNENFORCED, SESSION_RESUMED
from hachi.core.llm import find_model_mistakes
from hachi.core.sessions import SavedSession, SessionStore
from hachi.core.storage import is_damage
from hachi.gateway.errors import explain_failed_call
from hachi.gateway.orchestrator import AgentSession, boot_agent
from hachi.gateway.schedule_service import ScheduleService
from hachi.gateway.workspace import ensure_device_permissions, ensure_workspace

console = Console()
errors = Console(stderr=True)

# How long the tools of a stopped turn may take to finish before Hachi says that it waits.
_EXIT_GRACE_SECONDS = 0.5


def _render_event(event_type: str, data: dict[str, Any]) -> None:
    """Render each significant action of a turn in the terminal as it happens.

    The ExecutionLoop calls this for every event.
    """
    if event_type in ("thinking", "thinking.step"):
        iteration = data.get("iteration", "?")
        console.print(Rule(f"[dim]Step {iteration}[/dim]", style="dim"))

    elif event_type in ("tool_call", "tool.call.started"):
        tool_name = data.get("name", "unknown")
        tool_input = data.get("input", {})

        # Format the input nicely
        input_display = json.dumps(tool_input, indent=2, default=str)
        if len(input_display) > 300:
            input_display = input_display[:300] + "\n  ..."

        console.print(
            Panel(
                f"[bold yellow]{tool_name}[/bold yellow]\n[dim]{input_display}[/dim]",
                title="[bold cyan]Tool Call[/bold cyan]",
                border_style="cyan",
                padding=(0, 1),
            )
        )

    elif event_type in ("tool_result", "tool.call.completed"):
        tool_name = data.get("name", "unknown")
        result = data.get("result", data.get("result_preview", ""))

        # Truncate long results for display
        if len(result) > 400:
            display_result = result[:400] + "\n..."
        else:
            display_result = result

        console.print(
            Panel(
                f"[dim]{display_result}[/dim]",
                title=f"[bold green]Result: {tool_name}[/bold green]",
                border_style="green",
                padding=(0, 1),
            )
        )

    elif event_type in ("text_chunk", "text.stream.delta"):
        # Intermediate text from the model (before it decides on a tool call)
        text = data.get("text", "")
        if text.strip():
            console.print(f"  [dim italic]{text[:200]}[/dim italic]")

    elif event_type in ("compaction", "memory.compaction"):
        old_skill = data.get("old_skill", "none")
        new_skill = data.get("new_skill", "unknown")
        console.print(
            Panel(
                f"[bold]Context switch detected[/bold]\n"
                f"[dim]{old_skill}[/dim] -> [bold cyan]{new_skill}[/bold cyan]\n"
                f"[dim]Previous task context compacted to save tokens.[/dim]",
                title="[bold yellow]Memory Compaction[/bold yellow]",
                border_style="yellow",
                padding=(0, 1),
            )
        )

    elif event_type == "boot.progress":
        idx = data.get("index", "?")
        total = data.get("total", "?")
        message = data.get("message", "Booting")
        console.print(f"[dim]Boot {idx}/{total}: {escape(str(message))}[/dim]")

    elif event_type == "boot.complete":
        console.print("[green]Runtime boot complete.[/green]")

    elif event_type == "permission.decided":
        decision = data.get("decision", "unknown")
        tool = data.get("tool", "unknown")
        console.print(f"[bold]Permission {decision}[/bold] for {tool}")

    elif event_type == "subagent.started":
        console.print(f"[cyan]Sub-agent started:[/cyan] {data.get('role', 'unknown')}")

    elif event_type == "subagent.completed":
        console.print(
            f"[cyan]Sub-agent completed:[/cyan] {data.get('role', 'unknown')} "
            f"({data.get('status', 'unknown')})"
        )


def _run_repl(resume_session_id: str | None = None) -> None:
    """Start the compatibility Rich REPL agent session.

    Args:
        resume_session_id: Prior session id to replay into the new REPL session.
    """
    _start_log_file()
    ensure_workspace()
    _apply_quick_setup_if_needed()
    stop_if_database_damaged()

    # Ensure device permissions exist (runs wizard on first launch)
    ensure_device_permissions(console)

    console.print("[dim]Booting Hachi...[/dim]")

    try:
        agent: AgentSession = boot_agent(
            on_event=_render_event,
            resume_session_id=resume_session_id,
        )
    except Exception as e:
        console.print(f"\n[bold red]Failed to boot agent:[/] {escape(str(e))}")
        console.print(
            "[yellow]Hint: Make sure your ANTHROPIC_API_KEY environment variable is set.[/yellow]"
        )
        raise typer.Exit(1) from None

    # Boot banner with permission tier
    skill_count = agent.skill_engine.node_count
    perm_summary = agent.permission_gate.summary

    console.print(
        Panel(
            f"[bold magenta]Hachi is online.[/bold magenta]\n"
            f"Skills loaded: [cyan]{skill_count}[/cyan] | {perm_summary}\n"
            f"Type [bold]'exit'[/bold] or [bold]'quit'[/bold] to terminate.",
            border_style="magenta",
        )
    )
    for notice in _settings_notices(load_effective_config()):
        console.print(notice, style="yellow", markup=False)

    schedules = ScheduleService(
        boot_agent, _render_event, lambda *ended: forget_late_writes([ended])
    )
    schedules.start()
    try:
        stop_as_with_ctrl_c()
        _talk(agent)
    finally:
        ignore_repeats()
        agent.shutdown()
        schedules.stop()


def _talk(agent: AgentSession) -> None:
    """Send what the user types to *agent* until they end the session."""
    while True:
        try:
            user_input = Prompt.ask("\n[bold cyan]You[/bold cyan]")

            if user_input.strip().lower() in ["exit", "quit"]:
                console.print("[dim]Shutting down Hachi...[/dim]")
                break

            if not user_input.strip():
                continue

            # The loop will emit events via _render_event as it executes
            with finish_turn_first(agent.end_turns):
                response = agent.chat(user_input)

            # Render the final response
            console.print(Rule("[bold magenta]Hachi[/bold magenta]", style="magenta"))
            console.print(Markdown(read_ending(response).as_one_text()))

        except KeyboardInterrupt:
            console.print("\n[dim]Session interrupted. Shutting down...[/dim]")
            break
        except EOFError:  # Ctrl+D, or the end of a file that is piped in (BB-540).
            console.print("\n[dim]Shutting down Hachi...[/dim]")
            break
        except Exception as e:
            console.print(f"\n[bold red]Error:[/] {escape(explain_failed_call(e))}")


def _resolve_resume_target(*, resume: bool, continue_latest: bool) -> str | None:
    """Resolve which prior session (if any) to resume into the new session.

    ``--continue`` picks the most recent session non-interactively; ``--resume``
    prints a numbered list and asks the operator to choose. Returns the chosen
    session id, or None when nothing is selected.
    """
    if not (resume or continue_latest):
        return None

    store = SessionStore()
    try:
        if continue_latest:
            sid = store.get_latest_session_id()
            if not sid:
                console.print("[yellow]No previous session to continue. Starting fresh.[/yellow]")
            return sid

        sessions = store.get_recent_sessions(limit=10)
        if not sessions:
            console.print("[yellow]No previous sessions found. Starting fresh.[/yellow]")
            return None

        console.print(Rule("[bold magenta]Resume a session[/bold magenta]", style="magenta"))
        for index, item in enumerate(sessions, start=1):
            started = str(item.get("started_at", ""))[:19].replace("T", " ")
            turns = item.get("total_turns", 0)
            model = item.get("model", "unknown")
            title = (item.get("title") or "").strip()
            title_prefix = f"[white]{title}[/white]  " if title else ""
            console.print(
                f"  [cyan]{index}[/cyan]. {title_prefix}{started}"
                f"  ·  {turns} turns  ·  [dim]{model}[/dim]"
            )

        choice = Prompt.ask(
            "Select a session number (or press Enter to start fresh)", default=""
        ).strip()
        if not choice:
            return None
        try:
            selected = sessions[int(choice) - 1]
        except (ValueError, IndexError):
            console.print("[yellow]Invalid selection. Starting fresh.[/yellow]")
            return None
        return str(selected.get("id"))
    finally:
        store.shutdown()


def _launch_assistant(
    *, repl: bool, resume: bool, continue_latest: bool, offer_setup: bool = True
) -> None:
    """Shared entry point for `hachi` and `hachi run`.

    REST-only: boots an in-process gateway HTTP server on loopback and launches
    the Hachi Cockpit (Textual TUI) against it over the typed REST/SSE API. This is
    the same gateway that serves the web UI. Pass ``--repl`` for the legacy Rich REPL.
    ``offer_setup=False`` is for a caller that just ran the guided setup.
    """
    ensure_workspace()
    if offer_setup:
        _run_first_launch_setup()
    _apply_quick_setup_if_needed()
    if not _pre_flight_check():
        raise typer.Exit(1)
    stop_if_database_damaged()
    ensure_device_permissions(console)

    resume_id = _resolve_resume_target(resume=resume, continue_latest=continue_latest)
    if (resume or continue_latest) and not resume_id:
        # _resolve_resume_target already printed an appropriate message.
        pass

    if repl:
        _run_repl(resume_session_id=resume_id)
        return

    _launch_cockpit(resume_session_id=resume_id)


def _launch_cockpit(resume_session_id: str | None = None) -> None:
    """Boot an in-process gateway and run the Hachi Cockpit against it.

    The cockpit is a REST-only surface: it talks to the gateway over HTTP/SSE on
    loopback, never to the orchestrator in-process. The gateway (and its attached
    runtime) is torn down cleanly when the cockpit exits.

    Args:
        resume_session_id: The saved conversation to show and carry on, if any. When the
            gateway can't add to it, the first new session starts with its messages.
    """
    from hachi.daemon import _default_log_path, setup_rotating_log
    from hachi.tui.cockpit.app import CockpitApp

    # Route gateway/uvicorn logs to a rotating file so they never spew over the
    # Textual UI (or leave a stray traceback on exit). The cockpit owns the
    # terminal; the gateway runs silently in a background thread.
    if not any(hasattr(h, "baseFilename") for h in logging.getLogger().handlers):
        setup_rotating_log(_default_log_path())

    host = "127.0.0.1"
    stop_as_with_ctrl_c()
    try:
        token = _resolve_gateway_auth_token(host)
        with finish_first() as stop:
            server, base_url, runtime = _start_gateway_server(
                host=host,
                port=0,
                attach_runtime=True,
                resume_session_id=resume_session_id,
            )
    except OSError as exc:
        console.print(f"[bold red]Failed to start the gateway:[/] {escape(str(exc))}")
        raise typer.Exit(1) from exc

    try:
        if runtime is None:
            cockpit = CockpitApp(base_url, token, resume_session_id)
        else:
            leave_with_the_terminal(runtime.shutdown)
            # Without this, a search for facts can begin while the app closes (BB-589).
            cockpit = CockpitApp(base_url, token, resume_session_id, runtime.begin_shutdown)
        with finish_first(cockpit.leave_when_ready):
            if not stop.is_requested:
                cockpit.run()
    finally:
        ignore_repeats()  # Textual's loop took its handler for SIGTERM away.
        if runtime is not None:
            runtime.shutdown()
        server.stop()
        _say_what_still_runs(threading.enumerate(), console.print)


def _say_what_still_runs(
    threads: list[threading.Thread], say: Callable[[str], None] = console.print
) -> None:
    """Explain the wait when a tool outlives the turn that was stopped.

    Python exits when these threads have ended, so a running tool isn't cut off halfway.
    """
    deadline = time.monotonic() + _EXIT_GRACE_SECONDS
    for thread in threads:
        if not thread.name.startswith(TOOL_THREAD_PREFIX):
            continue
        thread.join(max(deadline - time.monotonic(), 0))
        if thread.is_alive():
            say("A tool is still running. Hachi closes when it has finished.")
            return


def _run_once(prompt: str, session_id: str | None = None) -> None:
    """Run a single agent turn non-interactively and print the reply.

    Powers ``hachi run --once`` (and the bare positional ``hachi run "<task>"``):
    boots an agent, runs one :meth:`AgentSession.chat` turn, writes ONLY the reply
    to stdout so it pipes byte-clean into scripts and CI, then exits with a
    :class:`RunStatus`. What the user must know, errors included, goes to stderr, and
    Hachi's log records go to its log file. The turn goes on with the saved conversation
    *session_id*, or starts a new one.
    """
    _start_log_file()
    for notice in _settings_notices(_load_usable_settings(errors)):
        _say_notice(notice)
    stop_if_database_damaged()
    if session_id is None:
        _run_task(prompt, None)
        return
    try:
        with keep_conversation(session_id) as saved:
            _run_task(prompt, saved)
    except ConversationUnavailableError as exc:
        _say_error("Error:", exc.detail)
        raise typer.Exit(exc.status) from None
    except sqlite3.Error as exc:
        _say_error("Error:", f"The saved conversations can't be read: {exc}")
        raise typer.Exit(RunStatus.FAILED) from None


def _run_task(prompt: str, saved: SavedSession | None) -> None:
    """Run the turn of :func:`_run_once`, in the conversation *saved* or in a new one."""
    with WaitingNotice(_say_notice) as waiting:
        agent = _boot_for_one_task(waiting, saved)
        agent.surface = "cli"  # Also in a conversation that was started somewhere else.
        try:
            stop_as_with_ctrl_c()
            with finish_turn_first(agent.end_turns):
                response = agent.chat(prompt)
            tools_ran = bool(agent.loop.last_tool_calls)
            conversation_id = agent.snapshot_session_state().session_id
        except Exception as exc:  # noqa: BLE001 - a turn failure is a clean exit 1
            _say_error("Error:", explain_failed_call(exc))
            if agent.loop.last_tool_calls:
                _say_notice(TOOLS_RAN)
            raise typer.Exit(RunStatus.FAILED) from None
        finally:
            ignore_repeats()
            try:
                agent.shutdown()
            except Exception:  # noqa: BLE001 - shutdown is best-effort
                pass
            _say_what_still_runs(threading.enumerate(), _say_notice)

    _say_notice(f"Conversation: {conversation_id}")
    outcome = turn_outcome(response)
    if outcome is not TurnOutcome.EMPTY:
        # Raw echo (not console.print): keep stdout unwrapped and ANSI-free so the
        # reply pipes cleanly into `jq`, files, and downstream commands.
        typer.echo(unquote_markers(response))
    if outcome is not TurnOutcome.FINISHED:
        _say_notice(explain(read_ending(response), tools_ran=tools_ran))
        raise typer.Exit(run_status(outcome))


def _settings_notices(settings: ResolvedConfig) -> list[str]:
    """Return what the user should know about their settings before a session starts."""
    tier_notice = permissions_in_force().notice
    return [*([tier_notice] if tier_notice else []), *find_model_mistakes(settings)]


def _say_error(label: str, reason: str) -> None:
    """Print a failure on stderr, with *reason* as plain text on the same line."""
    errors.print(Text.assemble((label, "bold red"), " ", reason), soft_wrap=True)


def _say_notice(line: str) -> None:
    """Print *line* on stderr."""
    errors.print(Text(line, style="yellow"), soft_wrap=True)


def _boot_for_one_task(waiting: WaitingNotice, saved: SavedSession | None) -> AgentSession:
    """Boot the agent for one task, or say why it can't start and exit."""
    boot_events: set[str] = set()

    def _on_event(event_type: str, data: dict[str, Any]) -> None:
        boot_events.add(event_type)
        if event_type == BUDGET_UNENFORCED:
            _say_notice(data["message"])
        waiting.on_event(event_type, data)

    try:
        agent = boot_agent(on_event=_on_event, resume_session_id=saved)
    except Exception as exc:  # noqa: BLE001 - any boot failure is a clean exit 1
        if is_damage(exc):
            stop_if_database_damaged(thorough=True)
        _say_error("Failed to boot agent:", str(exc) or type(exc).__name__)
        _say_notice("Run `hachi doctor` to see what is wrong.")
        raise typer.Exit(RunStatus.FAILED) from None
    if saved is not None and SESSION_RESUMED not in boot_events:
        # The agent starts without the history then, and would answer as if there were none.
        agent.shutdown()
        _say_error("Error:", f"The messages of the conversation {saved.saved_id} can't be read.")
        raise typer.Exit(RunStatus.FAILED)
    return agent
