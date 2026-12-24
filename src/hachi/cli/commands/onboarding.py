"""Commands that set up Hachi: the workspace, guided setup, permissions, and a reset."""

from __future__ import annotations

from contextlib import contextmanager
from pathlib import Path
from typing import TYPE_CHECKING

import typer
from rich.console import Console
from rich.markup import escape
from rich.panel import Panel

from hachi.cli.commands.gateway import (
    _SERVE_DEFAULT_HOST,
    _SERVE_DEFAULT_NO_FRONTEND,
    _SERVE_DEFAULT_PORT,
    serve,
)
from hachi.cli.first_run import _load_usable_settings
from hachi.cli.launch import _launch_assistant
from hachi.core.config import (
    DEFAULT_MODEL,
    OnboardingService,
    PermissionTier,
    SettingsFileError,
    SetupTier,
    find_chosen_provider,
    find_ready_provider,
    get_hachi_paths,
    load_effective_config,
    permissions_in_force,
    save_permission_tier,
)
from hachi.core.security import (
    CredentialVault,
    GrantError,
    lock_permissions,
    require_one_item,
    write_permissions,
)
from hachi.gateway.workspace import (
    ensure_workspace,
    get_permissions_file,
    get_workspace_dir,
    run_permissions_wizard,
    show_current_permissions,
)

if TYPE_CHECKING:
    from collections.abc import Iterator

console = Console()

_SETUP_TIER_OPTION = typer.Option(
    None,
    "--tier",
    case_sensitive=False,
    help="Setup tier. Default: the tier you have, or lightning.",
)
_PERMISSION_TIER_OPTION = typer.Option(
    None,
    "--permission-tier",
    case_sensitive=False,
    help="Permission tier. Default: the tier you have, or guided.",
)


def onboard() -> None:
    """Initialize the ~/.hachi/ workspace.

    Run this when installing the agent for the first time.
    """
    try:
        ensure_workspace()
        console.print(
            Panel(
                "[bold green]Hachi workspace initialized successfully![/bold green]\n\n"
                f"Your config directory: [cyan]{get_workspace_dir()}[/cyan]\n"
                f"Your skills directory: [cyan]{get_hachi_paths().skills_dir}[/cyan]",
                title="Setup Complete",
            )
        )
    except Exception as e:
        console.print(f"[bold red]Error initializing workspace:[/] {e}")


def _run_quickstart_wizard(
    *,
    provider: str | None = None,
    model: str | None = None,
    base_url: str | None = None,
    tier: str | None = None,
    yes: bool = False,
    skip_verify: bool = False,
) -> None:
    """Shared handler for ``hachi quickstart`` and ``hachi init``."""
    from hachi.cli.wizard import run_guided_setup

    ensure_workspace()
    try:
        result = run_guided_setup(
            console=console,
            provider=provider,
            model=model,
            base_url=base_url,
            tier=tier,
            yes=yes,
            skip_verify=skip_verify,
        )
    except KeyboardInterrupt:
        console.print(
            "  Your settings weren't changed. Type [bold]hachi quickstart[/bold] to start over."
        )
        raise typer.Exit(130) from None
    except ValueError as e:
        console.print(f"[red]Setup failed:[/red] {e}")
        raise typer.Exit(1) from e

    if result.next_action == "run":
        _launch_assistant(repl=False, resume=False, continue_latest=False, offer_setup=False)
    elif result.next_action == "serve":
        # Pass the defaults explicitly: ``serve`` is a Typer command, so calling it
        # bare hands its ``OptionInfo`` sentinels to the gateway as real values
        # (BB-109 / #184).
        serve(
            host=_SERVE_DEFAULT_HOST,
            port=_SERVE_DEFAULT_PORT,
            no_frontend=_SERVE_DEFAULT_NO_FRONTEND,
            open_browser=True,
        )


def quickstart(
    provider: str | None = typer.Option(
        None,
        "--provider",
        help=(
            "anthropic | openai-compatible | gemini | openrouter | groq | "
            "deepseek | together | ollama | custom (skips the prompt)."
        ),
    ),
    model: str | None = typer.Option(
        None, "--model", help="Override the default model id for the selected provider."
    ),
    base_url: str | None = typer.Option(
        None,
        "--base-url",
        help=(
            "Endpoint for --provider custom or ollama, e.g. http://127.0.0.1:1234/v1 "
            "(LM Studio, vLLM, llama.cpp). http:// is accepted for local services."
        ),
    ),
    tier: str | None = typer.Option(
        None, "--tier", help="Safety tier: sandbox | guided | unrestricted (skips the prompt)."
    ),
    yes: bool = typer.Option(False, "--yes", "-y", help="Accept defaults without prompting."),
    skip_verify: bool = typer.Option(
        False, "--skip-verify", help="Skip live provider connectivity verification."
    ),
) -> None:
    """Set up Hachi interactively: pick a provider, verify credentials live, and set guardrails."""
    _run_quickstart_wizard(
        provider=provider,
        model=model,
        base_url=base_url,
        tier=tier,
        yes=yes,
        skip_verify=skip_verify,
    )


def init_command(
    provider: str | None = typer.Option(
        None,
        "--provider",
        help=(
            "anthropic | openai-compatible | gemini | openrouter | groq | "
            "deepseek | together | ollama | custom (skips the prompt)."
        ),
    ),
    model: str | None = typer.Option(
        None, "--model", help="Override the default model id for the selected provider."
    ),
    base_url: str | None = typer.Option(
        None,
        "--base-url",
        help=(
            "Endpoint for --provider custom or ollama, e.g. http://127.0.0.1:1234/v1 "
            "(LM Studio, vLLM, llama.cpp). http:// is accepted for local services."
        ),
    ),
    tier: str | None = typer.Option(
        None, "--tier", help="Safety tier: sandbox | guided | unrestricted (skips the prompt)."
    ),
    yes: bool = typer.Option(False, "--yes", "-y", help="Accept defaults without prompting."),
    skip_verify: bool = typer.Option(
        False, "--skip-verify", help="Skip live provider connectivity verification."
    ),
) -> None:
    """Guided first-time setup (alias for ``hachi quickstart``)."""
    _run_quickstart_wizard(
        provider=provider,
        model=model,
        base_url=base_url,
        tier=tier,
        yes=yes,
        skip_verify=skip_verify,
    )


def permissions(
    reset: bool = typer.Option(
        False, "--reset", help="Re-run the permissions wizard from scratch."
    ),
    tier: str | None = typer.Option(
        None, "--tier", help="Set the tier directly: sandbox, guided, or unrestricted."
    ),
    allow: str | None = typer.Option(None, "--allow", help="Add a folder path to allowed_paths."),
    block: str | None = typer.Option(None, "--block", help="Add a folder path to blocked_paths."),
) -> None:
    """View or modify device permissions.

    Without flags, shows the current permission configuration.
    Use --reset to re-run the wizard, --tier to switch tiers,
    or --allow/--block to add paths. These three can be used together.
    """
    permissions_file = get_permissions_file()

    if reset:
        if tier or allow or block:
            console.print(
                "[red]--reset asks for the tier and the folders itself.[/red] "
                "Run it without other options."
            )
            raise typer.Exit(2)
        with _exit_if_not_saved():
            run_permissions_wizard(console, from_scratch=True)
        return

    # A folder that can't be saved refuses the whole command, before the tier changes.
    with _exit_if_not_saved():
        for folder in filter(None, (allow, block)):
            require_one_item(_resolve_folder(folder))

    # The tier comes first, because it can create the file and change its folders.
    if tier:
        _set_tier(permissions_file, tier)
    if allow:
        _modify_permissions_path(permissions_file, "allowed_paths", allow, "add", console)
    if block:
        _modify_permissions_path(permissions_file, "blocked_paths", block, "add", console)
    if tier or allow or block:
        show_current_permissions(console)
        return

    # No flags: Show current permissions
    if not permissions_file.exists():
        console.print(
            "[yellow]No permissions configured yet, so Hachi uses the sandbox tier.[/yellow]"
        )
        console.print("Run [bold]hachi permissions --reset[/bold] to set up permissions.")
        return

    show_current_permissions(console)


@contextmanager
def _exit_if_not_saved() -> Iterator[None]:
    """End the command with the reason when the settings or permissions file refuses a change."""
    try:
        yield
    except (GrantError, SettingsFileError) as exc:
        console.print(f"[red]Not saved:[/red] {escape(exc.detail)}", soft_wrap=True)
        raise typer.Exit(1) from exc


def _resolve_folder(folder: str) -> str:
    """Return the full path that the permissions file gets for *folder*."""
    return str(Path(folder).expanduser().resolve())


def _set_tier(permissions_file: Path, tier: str) -> None:
    """Save the tier for ``--tier``, and show the permissions that are now in force."""
    if tier not in ("sandbox", "guided", "unrestricted"):
        console.print(
            f"[bold red]Invalid tier:[/] '{tier}'. Must be: sandbox, guided, unrestricted."
        )
        raise typer.Exit(1)

    with _exit_if_not_saved():
        change = save_permission_tier(tier, permissions_file=permissions_file)
    console.print(f"[bold green]Permission tier set to:[/] {tier}")
    if change.kept:
        console.print(f"Kept your settings: {', '.join(change.kept)}.")
    if change.backup:
        console.print(
            "[yellow]Hachi couldn't read the old permissions file, so it wrote a new one.[/] "
            f"Your blocked folders are in it, and the old file is at {change.backup}."
        )


def _modify_permissions_path(
    permissions_file: Path,
    field: str,
    path: str,
    action: str,
    console: Console,
) -> None:
    """Modify a path field (allowed_paths or blocked_paths) in device-permissions.og.

    Reads the current file, finds the filesystem node's config, appends the path,
    and rewrites the file cleanly.

    Args:
        permissions_file: Path to device-permissions.og.
        field: 'allowed_paths' or 'blocked_paths'.
        path: The path string to add.
        action: 'add' (future: 'remove').
        console: Rich console for output.

    Raises:
        typer.Exit: If the path can't be saved.
    """
    if not permissions_file.exists():
        console.print(
            "[yellow]No permissions file found. Run 'hachi permissions --reset' first.[/yellow]"
        )
        raise typer.Exit(1)

    resolved = _resolve_folder(path)
    with _exit_if_not_saved():
        require_one_item(resolved)
        with lock_permissions(permissions_file):
            _add_to_field(permissions_file, field, resolved, console)


def _add_to_field(permissions_file: Path, field: str, resolved: str, console: Console) -> None:
    """Append *resolved* to the line of *field*, inside ``lock_permissions``."""
    lines = permissions_file.read_text(encoding="utf-8").splitlines()
    modified = False

    for i, line in enumerate(lines):
        if line.strip().startswith(f"{field}="):
            current_value = line.split("=", 1)[1].strip()
            if current_value == "*":
                console.print(f"[yellow]{field} already holds every folder.[/yellow]")
                return
            # Compare exact comma-separated tokens, not a substring (otherwise
            # adding 'C:\\a' is wrongly rejected when 'C:\\abc' is already present).
            existing = [token.strip() for token in current_value.split(",") if token.strip()]
            if resolved in existing:
                console.print(f"[yellow]'{resolved}' is already in {field}.[/yellow]")
                return
            existing.append(resolved)
            lines[i] = f"{field}={', '.join(existing)}"
            modified = True
            break

    if not modified:
        console.print(
            f"[red]Could not find '{field}' in the permissions file. Re-run with --reset.[/red]"
        )
        raise typer.Exit(1)

    write_permissions(permissions_file, "\n".join(lines) + "\n")
    console.print(f"[bold green]Added[/] '{resolved}' to {field}.")


def reauth() -> None:
    """Clear stored API credentials (like Slack/Notion tokens) so you can update them."""
    vault = CredentialVault()
    deleted = vault.clear_all()
    if deleted > 0:
        console.print(
            Panel(
                "[bold green]Credentials cleared successfully![/bold green]\n\n"
                "The next time you boot Hachi and trigger an integration,\n"
                "you will be prompted to enter your new tokens.",
                title="Reauthentication Complete",
                border_style="green",
            )
        )
    else:
        console.print("[yellow]No credentials vault found. You're already starting fresh.[/yellow]")


def setup(
    tier: SetupTier | None = _SETUP_TIER_OPTION,
    permission_tier: PermissionTier | None = _PERMISSION_TIER_OPTION,
) -> None:
    """Run or resume setup without launching a session.

    It keeps the provider you chose. To change it, use hachi quickstart.
    """
    _load_usable_settings()
    ensure_workspace()

    service = OnboardingService()
    chosen_tier = tier or service.resume_state().selected_tier or "lightning"
    answers: dict[str, object] = {}
    if find_chosen_provider(service) is None:
        answers["provider"] = find_ready_provider(service) or {
            "kind": "anthropic",
            "api_key_env": "ANTHROPIC_API_KEY",
            "model": DEFAULT_MODEL,
        }
    if permission_tier is not None:
        answers["permission_tier"] = permission_tier
    with _exit_if_not_saved():
        service.apply_setup(service.build_tier_plan(chosen_tier, answers))
    permissions = permissions_in_force()
    provider = load_effective_config().provider

    # Validate the API key immediately after saving. Surface missing keys now,
    # not cryptically at boot time.
    key_ok, key_msg = service.validate_provider(
        kind=provider.kind, api_key_env=provider.api_key_env
    )
    key_status = "[green]✓ API key found.[/green]" if key_ok else f"[yellow]⚠ {key_msg}[/yellow]"
    if not key_ok and not service.needs_provider_key():
        key_status = "[green]✓ A key was found, or this server needs none.[/green]"

    console.print(
        Panel(
            "[bold green]Setup saved.[/bold green]\n\n"
            f"Tier: [cyan]{chosen_tier}[/cyan]\n"
            f"Provider: [cyan]{provider.kind}[/cyan]\n"
            f"Permission tier: [cyan]{permissions.tier}[/cyan]\n"
            f"{key_status}\n\n"
            "You can rerun setup anytime with [bold]hachi setup[/bold].",
            title="Onboarding",
        )
    )
    if permissions.notice:
        console.print(permissions.notice, style="yellow", markup=False)

    # Post-setup suggestion chips: starter prompts for the first session.
    try:
        from hachi.core.config import chips_for_context, render_chips_text

        chips = chips_for_context(max_chips=4, prioritise_composer=True)
        header = "Start here. Paste any prompt into the agent:"
        chips_text = render_chips_text(chips, header=header)
        console.print(f"\n[dim]{chips_text}[/dim]")
        console.print("\n[dim]Run [bold]hachi run[/bold] to open the agent.[/dim]")
    except Exception:
        pass  # Chips are cosmetic; never block setup completion.


def register(app: typer.Typer) -> None:
    """Add the onboarding commands to the CLI app."""
    app.command()(onboard)
    app.command()(quickstart)
    app.command("init")(init_command)
    app.command()(permissions)
    app.command()(reauth)


def register_setup(app: typer.Typer) -> None:
    """Add the setup command to the CLI app, after the gateway commands."""
    app.command()(setup)
