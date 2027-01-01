"""Commands for Google Workspace, model providers, and the secret store that holds keys."""

from __future__ import annotations

import json
from typing import TYPE_CHECKING

import typer
from rich.console import Console
from rich.panel import Panel
from rich.text import Text

from hachi.cli.commands._provider_key_names import print_other_keys
from hachi.cli.commands._refused_saves import (
    delete_key,
    explaining_refused_saves,
    print_closed_stores,
)
from hachi.core.config import load_effective_config, read_env
from hachi.core.security import create_default_secret_store, read_own_env_file

if TYPE_CHECKING:
    from hachi.core.config import ProviderSettings
    from hachi.core.security import SecretStore

console = Console()


def _google_hub_scopes() -> list[str]:
    """Collect every scope the Google tools need, so one consent screen grants them all."""
    from hachi.integrations.google import GoogleIntegrationHub

    hub = GoogleIntegrationHub()
    all_scopes: list[str] = []
    for svc in hub._services:
        for scope in svc.required_scopes:
            if scope not in all_scopes:
                all_scopes.append(scope)
    return all_scopes


def google_auth(
    as_json: bool = typer.Option(False, "--json", help="Emit result as JSON."),
    revoke: bool = typer.Option(
        False,
        "--revoke",
        help="End Hachi's access at Google, delete the saved sign-in, and exit.",
    ),
) -> None:
    """Authenticate with Google Workspace (Gmail, Calendar, Drive, …).

    Opens a browser window to complete the OAuth consent flow.  Credentials
    are cached in the secure store so subsequent runs do not re-prompt.

    Requires GOOGLE_CLIENT_ID (and optionally GOOGLE_CLIENT_SECRET) to be set
    in your environment.  Run ``hachi doctor`` to check the current status.
    ``--revoke`` needs neither, and ends with status 1 if Google doesn't confirm.
    """
    if revoke:
        from hachi.cli.commands._google_access import revoke_google_access

        revoke_google_access(console, create_default_secret_store(), as_json=as_json)
        return

    client_id = read_env("GOOGLE_CLIENT_ID", "")
    if not client_id:
        msg = (
            "GOOGLE_CLIENT_ID is not set.  "
            "Create OAuth 2.0 credentials at https://console.cloud.google.com/apis/credentials "
            "and export GOOGLE_CLIENT_ID=<your-id> before running this command."
        )
        if as_json:
            print(json.dumps({"ok": False, "error": "GOOGLE_CLIENT_ID not set", "detail": msg}))
            raise typer.Exit(1)
        console.print(f"[red]Error:[/red] {msg}")
        raise typer.Exit(1)

    from hachi.integrations.oauth import OAuthManager

    oauth = OAuthManager(secret_store=create_default_secret_store())

    all_scopes = _google_hub_scopes()
    if not as_json:
        console.print("[dim]If Google asks for consent, a browser window opens to finish.[/dim]")
    try:
        token = oauth.get_google_credentials(all_scopes)
        ok = bool(token)
    except Exception as exc:
        if as_json:
            print(json.dumps({"ok": False, "error": str(exc)}))
            raise typer.Exit(1) from exc
        console.print(f"[red]Authentication failed:[/red] {exc}")
        raise typer.Exit(1) from exc

    if as_json:
        print(json.dumps({"ok": ok, "scopes_requested": len(all_scopes)}))
        if not ok:
            raise typer.Exit(1)
        return

    if ok:
        console.print("[green]✓[/green] Google Workspace authenticated successfully.")
        console.print(
            f"  [dim]{len(all_scopes)} scope(s) granted. "
            "Gmail, Calendar, Drive and more are now available.[/dim]"
        )
    else:
        console.print("[red]Authentication did not return a token.[/red]")
        raise typer.Exit(1)


def models(
    json_output: bool = typer.Option(
        False, "--json", help="Output machine-readable JSON (for CI/automation)."
    ),
) -> None:
    """List models the active provider exposes; also shows all configured providers."""
    from hachi.core.llm import create_llm_client, resolve_available_models

    cfg = load_effective_config()
    provider = cfg.provider
    current = provider.model
    allowed = list(getattr(provider, "allowed_models", []) or [])

    provider_config = provider.model_dump()
    # A missing provider credential makes create_llm_client raise
    # (AnthropicClient.__init__ -> "ANTHROPIC_API_KEY must be provided…").
    # "No API key yet" is the expected first-run state, not an error, so degrade
    # to the configured model list rather than letting the traceback escape with
    # exit 1. Without this the "live discovery unavailable (offline or no API
    # key)" hint below would be unreachable, because construction fails first.
    # Mirrors the TUI/memory list path, which already wraps construction.
    discovered: list[str] = []
    client = None
    discovery_error: str | None = None
    try:
        client = create_llm_client(provider_config, secret_store=create_default_secret_store())
        try:
            discovered = client.list_models()
        finally:
            # Nested INSIDE the outer try so a failing close() is swallowed by the
            # same handler. In a sibling `finally`, a close failure (dead HTTP
            # session on a flaky network) would escape as the traceback this
            # handler exists to prevent. This is the shape the TUI/memory list
            # path already uses.
            close = getattr(client, "close", None)
            if callable(close):
                close()
    except Exception as exc:  # noqa: BLE001 - degrade, never crash on discovery
        # Offline, missing API key, *or a broken provider config*. The reason is
        # kept and surfaced below: a typo'd `kind`, a bad `base_url` or a bad
        # `api_key_ref` must not masquerade as "no API key yet". That is the one
        # case the user need not act on, and the bug this could otherwise hide.
        discovery_error = str(exc) or exc.__class__.__name__

    options = resolve_available_models(discovered, allowed, current)
    source = "allowlist" if allowed else ("provider" if discovered else "configured")
    result: dict[str, object] = {
        "provider": provider.kind,
        "current": current,
        "source": source,
        "restricted": bool(allowed),
        "models": options,
        # Additive: lets CI distinguish "no key yet" (expected) from a broken
        # provider config (actionable). Both share source == "configured".
        "discovery_error": discovery_error,
    }
    named_providers: dict[str, ProviderSettings] = getattr(cfg, "providers", {}) or {}
    if named_providers:
        result["other_providers"] = {
            n: {"kind": ps.kind, "default_model": ps.model} for n, ps in named_providers.items()
        }

    if json_output:
        # Plain print: Rich's console soft-wraps long JSON to terminal width.
        print(json.dumps(result, indent=2))
        return

    console.print(
        f"[bold]Models[/bold] for [cyan]{provider.kind}[/cyan]"
        f"  [dim](active · source: {source})[/dim]"
    )
    if not options:
        console.print("  [dim]no models available[/dim]")
    else:
        for name in options:
            mark = "  [green](current)[/green]" if name == current else ""
            console.print(f"  • {name}{mark}")
    if allowed:
        console.print("  [dim]switching is restricted to the configured allowlist.[/dim]")
    elif not discovered:
        # Exception messages routinely end in a period; strip it so the
        # "; showing the configured model." clause reads cleanly.
        detail = (discovery_error or "offline or no API key").rstrip(".")
        console.print(
            f"  [dim]live discovery unavailable: {detail}; showing the configured model.[/dim]"
        )

    if named_providers:
        console.print()
        console.print("[bold]Other configured providers[/bold]")
        for pname, ps in named_providers.items():
            console.print(f"  • [cyan]{pname}[/cyan]  [{ps.kind}]  default: {ps.model}")
        console.print(
            "  [dim]Switch with:[/dim]  /model <provider>  [dim]or[/dim]  /model <provider> <model>"
        )


def _delete_secret(store: SecretStore, name: str) -> None:
    """Delete a secret, or say that there is none with this name and exit."""
    is_recorded = any(row.get("name") == name for row in store.list_metadata())
    if not is_recorded and store.get(name) is None and read_own_env_file(name) is None:
        console.print(f"[yellow]Not found:[/yellow] {name!r}")
        print_closed_stores(console, name)
        raise typer.Exit(1)
    done = f"Deleted secret metadata and value for: [cyan]{name}[/cyan]"
    if not delete_key(console, name, store.delete, done):
        raise typer.Exit(1)


def _refuse_several_actions(*options: object) -> None:
    """End the command if more than one of its actions was asked for."""
    if sum(map(bool, options)) > 1:
        console.print("[red]Use only one of --set, --delete, --list, and --check.[/red]")
        raise typer.Exit(2)


def secrets(
    list_only: bool = typer.Option(False, "--list", help="List stored secret metadata."),
    delete: str | None = typer.Option(None, "--delete", help="Delete a secret by logical name."),
    check: bool = typer.Option(False, "--check", help="Run secret backend health check."),
    set_key: str | None = typer.Option(
        None,
        "--set",
        metavar="NAME[=VALUE]",
        help="Store a secret. NAME=VALUE works without a terminal; NAME prompts for the value.",
    ),
) -> None:
    """Inspect or manage secure secrets, with one of the options at a time."""
    _refuse_several_actions(list_only, delete, check, set_key)
    store = create_default_secret_store()

    if check:
        console.print(
            Panel(Text(json.dumps(store.healthcheck(), indent=2)), title="Secret backend health")
        )
        return

    if delete:
        _delete_secret(store, delete)
        return

    if set_key:
        import sys

        name, separator, inline_value = set_key.partition("=")
        name = name.strip()
        if not name:
            console.print(
                "[red]Error:[/red] --set needs a secret name, such as ANTHROPIC_API_KEY=..."
            )
            raise typer.Exit(1)
        if separator:
            value = inline_value.strip()
            if not value:
                console.print(
                    f"[red]No value provided for '{name}'. The secret was not saved.[/red]"
                )
                raise typer.Exit(1)
        else:
            if not sys.stdin.isatty():
                console.print("[red]--set needs NAME=VALUE when stdin is not a terminal.[/red]")
                console.print(f"Run: hachi secrets --set {name}=<your-key>")
                raise typer.Exit(1)
            value = typer.prompt(f"Value for '{name}'", hide_input=True, confirmation_prompt=True)
            if not value:
                console.print("[red]No value provided. The secret was not saved.[/red]")
                raise typer.Exit(1)
        with explaining_refused_saves(console):
            store.set(name, value, metadata={"name": name, "labels": {"source": "cli"}})
        console.print(f"[green]Saved[/green] secret: [cyan]{name}[/cyan]")
        print_other_keys(console, name)
        return

    if list_only:
        rows = store.list_metadata()
        console.print(Panel(Text(json.dumps(rows, indent=2)), title="Secret Metadata"))
        return

    console.print("Use --list, --delete <name>, --set <key>, or --check")


def register(app: typer.Typer) -> None:
    """Add the providers commands to the CLI app."""
    app.command("google-auth")(google_auth)
    app.command()(models)
    app.command()(secrets)
