"""MCP command group: manage Model Context Protocol server connections."""

from __future__ import annotations

import json
import shlex
from dataclasses import asdict, replace
from typing import Any

import typer
from rich.console import Console
from rich.markup import escape

from hachi.cli.first_run import _load_usable_settings
from hachi.core.config import SettingsFileError, get_hachi_paths, remove_mcp_server_setting
from hachi.core.mcp import MCPHealthStatus, MCPManager, MCPServerConfig, configured_servers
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


def _node_to_server_config(node: object, timeout: float) -> MCPServerConfig:
    """Build an :class:`MCPServerConfig` from an ``.og`` node with ``role=mcp``."""
    cfg_raw = getattr(node, "config", None)
    cfg_map: dict[str, object] = dict(cfg_raw) if isinstance(cfg_raw, dict) else {}
    transport_raw = str(cfg_map.get("transport", "stdio")).strip().lower()
    args_raw = str(cfg_map.get("args", "")).strip()
    env = {k.removeprefix("env_"): str(v) for k, v in cfg_map.items() if k.startswith("env_")}
    headers = {
        k.removeprefix("header_"): str(v) for k, v in cfg_map.items() if k.startswith("header_")
    }
    entry: dict[str, Any] = {
        "transport": transport_raw if transport_raw in ("stdio", "sse", "http") else "stdio",
        "command": str(cfg_map.get("command", "")),
        "args": shlex.split(args_raw) if args_raw else [],
        "url": str(cfg_map.get("url", "")),
        "env": env,
        "headers": headers,
        "boot_timeout_seconds": timeout,
        "request_timeout_seconds": timeout,
    }
    return MCPServerConfig.from_toml_entry(str(getattr(node, "name", "")), entry)


def _collect_enabled_configs(timeout: float) -> list[MCPServerConfig]:
    """Collect enabled MCP server configs from `.og` nodes and `settings.toml`."""
    from hachi.gateway.workspace import get_skills_dir
    from hachi.og_engine.engine import SkillEngine

    engine = SkillEngine()
    engine.load_directory(get_skills_dir())
    settings = _load_usable_settings(errors)
    nodes = list(engine.get_nodes_by_role("mcp"))

    configs: list[MCPServerConfig] = []
    seen_names: set[str] = set()
    for node in nodes:
        seen_names.add(node.name)
        if settings.mcp_servers.get(node.name, {}).get("enabled") is False:
            continue
        configs.append(_node_to_server_config(node, timeout))

    for name, entry in settings.mcp_servers.items():
        if name in seen_names or entry.get("enabled") is False:
            continue
        if not (entry.get("command") or entry.get("url")):
            continue
        cfg = MCPServerConfig.from_toml_entry(name, entry)
        configs.append(replace(cfg, boot_timeout_seconds=timeout, request_timeout_seconds=timeout))
    return configs


def _render_health_report(statuses: list[MCPHealthStatus], *, as_json: bool) -> None:
    """Render MCP health check results to stdout as JSON or Rich text."""
    if as_json:
        payload = {
            "servers": [asdict(status) for status in statuses],
            "healthy": all(status.healthy for status in statuses),
        }
        print(json.dumps(payload, indent=2))
        return

    console.print(f"[bold]MCP Health[/bold]  ({len(statuses)} checked)\n")
    for status in statuses:
        badge = "[green]healthy[/green]" if status.healthy else "[red]unhealthy[/red]"
        detail = (
            f"{status.latency_ms:.1f}ms, {status.tool_count} tool(s)"
            if status.healthy
            else escape(status.error or "unreachable")
        )
        console.print(
            f"  [bold cyan]{status.name}[/bold cyan]  {badge}  "
            f"[dim]({status.transport}) {detail}[/dim]",
            soft_wrap=True,
        )


@mcp_app.command("health")
def mcp_health(
    server: str | None = typer.Option(
        None, "--server", "-s", help="Check only the named MCP server."
    ),
    timeout: float = typer.Option(
        5.0, "--timeout", min=0.5, help="Per-server boot and ping timeout in seconds."
    ),
    as_json: bool = typer.Option(False, "--json", help="Emit health results as JSON."),
) -> None:
    """Connect to enabled MCP servers and probe each with a JSON-RPC ping.

    Exits with status 0 when all checked servers respond healthy, or 1 if any server
    fails to start or fails the ping probe.
    """
    configs = _collect_enabled_configs(timeout)
    if server is not None:
        configs = [cfg for cfg in configs if cfg.name == server]
        if not configs:
            if as_json:
                print(
                    json.dumps(
                        {"servers": [], "healthy": False, "error": f"Unknown server: {server}"}
                    )
                )
            else:
                console.print(f"[red]Not found or disabled:[/red] {escape(server)}")
            raise typer.Exit(1)

    if not configs:
        if as_json:
            print(json.dumps({"servers": [], "healthy": True}, indent=2))
        else:
            console.print("[dim]No enabled MCP servers configured.[/dim]")
        return

    manager = MCPManager()
    try:
        for cfg in configs:
            manager.setup_from_config(cfg)
        statuses = manager.health_check()
    finally:
        manager.shutdown()

    _render_health_report(statuses, as_json=as_json)
    if any(not status.healthy for status in statuses):
        raise typer.Exit(1)
