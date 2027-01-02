"""MCP command group: manage Model Context Protocol server connections."""

from __future__ import annotations

import json

import typer
from rich.console import Console
from rich.markup import escape

from hachi.cli.first_run import _load_usable_settings
from hachi.core.config import SettingsFileError, get_hachi_paths, remove_mcp_server_setting
from hachi.core.mcp import configured_servers
from hachi.core.storage import deleting

console = Console()
errors = Console(stderr=True)

mcp_app = typer.Typer(help="Manage Model Context Protocol (MCP) server connections.")

_MCP_ENV_OPTION = typer.Option(
    None,
    "--env",
    "-e",
    help="Environment variable as KEY=VALUE (repeatable). "
    "Stored in the .og node and injected when the server starts.",
)

_MCP_OG_TEMPLATE = """\
::node[{name}]
->[:role=mcp]
->[:keywords=mcp, {name}]

::dense
MCP server: {name}
Package: {package}

::config
command: npx
args: -y {package}
"""


@mcp_app.command("list")
def mcp_list(
    as_json: bool = typer.Option(False, "--json", help="Emit the server list as JSON."),
) -> None:
    """List all configured MCP servers.

    Shows the servers from .og nodes with role=mcp, which `hachi mcp add` writes, and those
    from settings.toml, where the web UI saves them. Values of environment variables and
    headers are not shown. This command reads the configuration only; a server's tools are
    known only while it runs (during an active agent session).
    """
    from hachi.gateway.workspace import get_skills_dir
    from hachi.og_engine.engine import SkillEngine

    engine = SkillEngine()
    engine.load_directory(get_skills_dir())
    settings = _load_usable_settings(errors)
    configured = configured_servers(engine.get_nodes_by_role("mcp"), settings.mcp_servers)

    if as_json:
        servers = [
            {
                "name": server.name,
                "command": server.command,
                "args": server.args,
                "url": server.url,
                "env_vars": [f"env_{name}" for name in server.env_names],
                "enabled": server.enabled,
            }
            for server in configured
        ]
        print(json.dumps({"servers": servers, "count": len(servers)}, indent=2))
        return

    if not configured:
        console.print(
            "[dim]No MCP servers configured.[/dim]\n"
            "Add one with: [cyan]hachi mcp add <name> <npm-package>[/cyan]"
        )
        return

    console.print(f"[bold]MCP Servers[/bold]  ({len(configured)} configured)\n")
    for server in configured:
        started_with = server.url or f"{server.command} {server.args}"
        env_note = f"  [dim]env: {', '.join(server.env_names)}[/dim]" if server.env_names else ""
        off_note = "" if server.enabled else "  [yellow](disabled)[/yellow]"
        console.print(
            f"  [bold cyan]{server.name}[/bold cyan]  [dim]{escape(started_with)}[/dim]"
            f"{env_note}{off_note}",
            soft_wrap=True,
        )


@mcp_app.command("add")
def mcp_add(
    name: str = typer.Argument(..., help="Short identifier for the server (e.g. 'github')."),
    package: str = typer.Argument(
        ..., help="npm package to run via npx (e.g. '@modelcontextprotocol/server-github')."
    ),
    env: list[str] | None = _MCP_ENV_OPTION,
    as_json: bool = typer.Option(False, "--json", help="Emit the created file path as JSON."),
) -> None:
    r"""Add a new MCP server by generating an .og node in your skills directory.

    Creates <skills-dir>/mcp-<name>.og with the command, package, and any env
    vars you supply. The server is activated the next time you start the agent.

    Example:
        hachi mcp add github @modelcontextprotocol/server-github \
            --env GITHUB_TOKEN=ghp_...
    """
    from hachi.gateway.workspace import get_skills_dir

    if not name.replace("-", "").replace("_", "").isalnum():
        console.print(
            f"[red]Invalid name:[/red] {name!r}. "
            "Use only letters, digits, hyphens, and underscores."
        )
        raise typer.Exit(2)

    skills_dir = get_skills_dir()
    dest = skills_dir / f"mcp-{name}.og"
    if dest.exists():
        console.print(
            f"[yellow]Already exists:[/yellow] {dest}\n"
            f"Edit it directly or remove it first with: "
            f"[cyan]hachi mcp remove {name}[/cyan]"
        )
        raise typer.Exit(1)

    is_off = _load_usable_settings(errors).mcp_servers.get(name, {}).get("enabled") is False
    og_text = _MCP_OG_TEMPLATE.format(name=name, package=package)

    env_lines: list[str] = []
    for item in env or []:
        if "=" not in item:
            console.print(f"[red]Invalid --env (expected KEY=VALUE):[/red] {item}")
            raise typer.Exit(2)
        key, value = item.split("=", 1)
        env_lines.append(f"env_{key.strip()}: {value.strip()}")
    if env_lines:
        og_text = og_text.rstrip() + "\n" + "\n".join(env_lines) + "\n"

    dest.write_text(og_text, encoding="utf-8")

    if as_json:
        print(json.dumps({"name": name, "file": str(dest), "package": package}, indent=2))
        return

    next_step = (
        '[yellow]It is turned off in your settings.[/yellow] Remove "enabled = false" from '
        f"{escape(f'[mcp_servers.{name}]')} in {get_hachi_paths().global_config_toml}, or turn "
        "it on in the web UI."
        if is_off
        else "Restart the agent to activate this MCP server."
    )
    console.print(
        f"[green]Created[/green] [cyan]{dest.name}[/cyan]\n"
        f"Package: {package}\n"
        f"{next_step}\n"
        f"[dim]Edit {dest} to add env vars or change the command.[/dim]"
    )


@mcp_app.command("remove")
def mcp_remove(
    name: str = typer.Argument(..., help="Server name as used in `hachi mcp list`."),
    yes: bool = typer.Option(False, "--yes", "-y", help="Skip confirmation prompt."),
) -> None:
    """Remove an MCP server that you added with `hachi mcp add` or in the web UI.

    Deletes the server's file (mcp-<name>.og in the user skills directory) and its entry in
    settings.toml. System-managed or bundled MCP nodes are not touched.
    """
    from hachi.gateway.workspace import get_skills_dir

    skills_dir = get_skills_dir()
    target = skills_dir / f"mcp-{name}.og"
    entry = _load_usable_settings(errors).mcp_servers.get(name, {})
    in_settings = bool(entry.get("command") or entry.get("url"))
    if not (target.exists() or in_settings):
        console.print(
            f"[red]Not found:[/red] mcp-{name}.og in {skills_dir}, or {name} in settings.toml\n"
            f"Run [cyan]hachi mcp list[/cyan] to see configured servers."
        )
        raise typer.Exit(1)

    places = ([target.name] if target.exists() else []) + ["settings.toml"] * in_settings
    if not yes:
        confirm = typer.confirm(f"Remove MCP server '{name}' ({' and '.join(places)})?")
        if not confirm:
            console.print("[dim]Aborted.[/dim]")
            raise typer.Exit(0)

    try:
        with deleting(target) as had_file:
            # The switch of a server with a file of its own has no use without the file.
            remove_mcp_server_setting(name, get_hachi_paths(), with_switch=had_file)
    except (OSError, SettingsFileError) as exc:
        console.print(f"[red]Nothing was removed:[/red] {escape(str(exc))}", soft_wrap=True)
        raise typer.Exit(1) from exc
    console.print(
        f"[green]Removed[/green] {name} from {' and '.join(places)}\n"
        "[dim]Chats that are open keep it until you restart Hachi.[/dim]"
    )


_DEFAULT_OAUTH_REDIRECT_URI = "http://127.0.0.1:8789/callback"


@mcp_app.command("auth")
def mcp_auth(
    name: str = typer.Argument(..., help="Configured remote MCP server name."),
    server_url: str | None = typer.Option(
        None, "--url", help="Remote MCP server URL (defaults to configured server URL)."
    ),
    client_id: str | None = typer.Option(
        None, "--client-id", help="Pre-registered OAuth client ID (skips dynamic registration)."
    ),
    code: str | None = typer.Option(
        None,
        "--code",
        help="Authorization code to exchange immediately (non-interactive flow).",
    ),
    code_verifier: str | None = typer.Option(
        None,
        "--code-verifier",
        help="PKCE code_verifier matching --code.",
    ),
) -> None:
    """Authenticate against a remote MCP server with OAuth 2.1 and PKCE S256."""
    import secrets as _secrets

    from hachi.core.mcp import (
        MCPOAuthError,
        MCPOAuthTokenStore,
        OAuthAuthorizationRequest,
        OAuthCodeExchangeRequest,
        build_authorization_url,
        discover_oauth_metadata,
        exchange_authorization_code,
        generate_pkce_challenge,
        register_dynamic_client,
    )

    redirect_uri = _DEFAULT_OAUTH_REDIRECT_URI
    resolved_url = server_url or str(
        _load_usable_settings(errors).mcp_servers.get(name, {}).get("url", "")
    )
    if not resolved_url:
        console.print(
            f"[red]No URL configured for MCP server {escape(name)!r}.[/red] "
            "Pass --url or configure it in settings.toml."
        )
        raise typer.Exit(2)

    try:
        prm, as_meta = discover_oauth_metadata(resolved_url)
        resolved_client_id = client_id
        client_secret: str | None = None
        if not resolved_client_id:
            if not as_meta.registration_endpoint:
                raise MCPOAuthError(
                    "Server does not advertise dynamic registration; pass --client-id."
                )
            resolved_client_id, client_secret = register_dynamic_client(
                as_meta.registration_endpoint, redirect_uri
            )

        resource = prm.resource if prm is not None else resolved_url
        if code:
            if not code_verifier:
                raise MCPOAuthError("--code-verifier is required when passing --code.")
            token = exchange_authorization_code(
                OAuthCodeExchangeRequest(
                    token_endpoint=as_meta.token_endpoint,
                    client_id=resolved_client_id,
                    code=code,
                    redirect_uri=redirect_uri,
                    code_verifier=code_verifier,
                    client_secret=client_secret,
                    resource=resource,
                )
            )
            MCPOAuthTokenStore().save(name, token)
            console.print(f"[green]Stored OAuth 2.1 token for MCP server {escape(name)}.[/green]")
            return

        pkce = generate_pkce_challenge()
        state = _secrets.token_urlsafe(24)
        auth_url = build_authorization_url(
            OAuthAuthorizationRequest(
                authorization_endpoint=as_meta.authorization_endpoint,
                client_id=resolved_client_id,
                redirect_uri=redirect_uri,
                pkce=pkce,
                state=state,
                resource=resource,
            )
        )
    except MCPOAuthError as exc:
        console.print(f"[red]OAuth error:[/red] {escape(exc.detail)}")
        raise typer.Exit(1) from exc

    console.print(f"[bold]Authorize MCP server {escape(name)}[/bold]\n")
    console.print(f"Open: {auth_url}\n")
    console.print(
        "Then finish with:\n"
        f"  [cyan]hachi mcp auth {escape(name)} --url {escape(resolved_url)} "
        f"--client-id {escape(resolved_client_id)} --code <CODE> "
        f"--code-verifier {pkce.code_verifier}[/cyan]"
    )


@mcp_app.command("auth-logout")
def mcp_auth_logout(
    name: str = typer.Argument(..., help="MCP server name whose OAuth token should be removed."),
) -> None:
    """Remove a stored OAuth 2.1 token for a remote MCP server."""
    from hachi.core.mcp import MCPOAuthTokenStore

    MCPOAuthTokenStore().delete(name)
    console.print(f"[green]Removed stored OAuth token for MCP server {escape(name)}.[/green]")
