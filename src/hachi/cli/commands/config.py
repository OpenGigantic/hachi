"""Commands that show, check, read, and change the settings."""

from __future__ import annotations

import json
from contextlib import contextmanager
from typing import TYPE_CHECKING, Any, cast

import typer
from rich.console import Console
from rich.markup import escape
from rich.panel import Panel
from rich.text import Text

from hachi.core.config import (
    InvalidCostCapError,
    OnboardingService,
    SettingsFileError,
    apply_connection_answers,
    edit_saved_settings,
    find_bad_values,
    find_unknown_keys,
    get_hachi_paths,
    load_effective_config,
    parse_cost_cap,
    permissions_in_force,
    read_env,
    resolve_enforced_caps,
    save_permission_tier,
    use_provider_in_force,
)
from hachi.core.llm import find_model_mistakes
from hachi.gateway.workspace import get_workspace_dir

if TYPE_CHECKING:
    from collections.abc import Iterator, Mapping

    from hachi.core.config import (
        HachiPaths,
        PermissionTier,
        ProviderSettings,
        ResolvedConfig,
        SettingsProblem,
    )

console = Console()


@contextmanager
def _exit_at_unusable_settings() -> Iterator[None]:
    """Say which value in the settings Hachi can't use, and exit."""
    try:
        yield
    except SettingsFileError as exc:
        console.print(
            f"[bold red]Hachi can't use your settings.[/bold red]\n{escape(exc.detail)}",
            soft_wrap=True,
        )
        raise typer.Exit(1) from exc


def _as_table(key: str, value: str) -> dict[str, Any]:
    """Return the settings table that holds *value* at the dotted *key*."""
    section, *fields = key.split(".")
    table: Any = value
    for field in reversed(fields):
        table = {field: table}
    return {section: table}


def config(
    show_paths: bool = typer.Option(
        False, "--paths", help="Show canonical config/data/cache/state paths."
    ),
) -> None:
    """Show the effective resolved configuration."""
    with _exit_at_unusable_settings():
        cfg = load_effective_config().model_dump(mode="python", exclude_none=True)
    console.print(
        Panel(Text(json.dumps(cfg, indent=2)), title="Effective Config", border_style="cyan")
    )

    if show_paths:
        p = get_hachi_paths()
        path_payload = {
            "config_dir": str(p.config_dir),
            "data_dir": str(p.data_dir),
            "cache_dir": str(p.cache_dir),
            "state_dir": str(p.state_dir),
            "settings_toml": str(p.global_config_toml),
        }
        console.print(
            Panel(
                Text(json.dumps(path_payload, indent=2)),
                title="Canonical Paths",
                border_style="magenta",
            )
        )


def _failed_setting(problem: SettingsProblem, source: str = "") -> dict[str, Any]:
    """Return the failed check for one setting. *source* is the file it is in, if known."""
    return {
        "name": problem.key,
        "ok": False,
        "detail": f"{problem.reason}. {problem.suggestion}".rstrip(),
        "file": source or problem.source,
        "key": problem.key,
        "suggestion": problem.suggestion,
    }


def _check_environment_caps(limits: Mapping[str, object]) -> list[dict[str, Any]]:
    """Check the caps that the environment adds to *limits*, the file's ``[limits]`` section."""
    try:
        resolve_enforced_caps(limits)
    except InvalidCostCapError as exc:
        return [{"name": "spending_caps", "ok": False, "detail": exc.detail}]
    return []


def _check_effective_config(paths: HachiPaths) -> list[dict[str, Any]]:
    """Check the settings that Hachi would start with, environment variables included."""
    from hachi.core.config import validate_config

    try:
        cfg = load_effective_config()
    except SettingsFileError as exc:
        return [_failed_setting(problem) for problem in exc.problems]
    except (ValueError, OSError) as exc:  # HACHI_CONFIG_STRICT turns warnings into errors.
        return [{"name": "settings_load", "ok": False, "detail": str(exc)}]
    service = OnboardingService(paths=paths)
    key_ok, key_msg = service.validate_provider(
        kind=cfg.provider.kind, api_key_env=getattr(cfg.provider, "api_key_env", None)
    )
    if not key_ok and not service.needs_provider_key():
        key_ok, key_msg = True, "A key was found, or this server needs none."
    report = validate_config(
        cfg,
        provider_key_ok=key_ok,
        provider_key_detail=key_msg,
        max_active_tokens_env=read_env("HACHI_MAX_ACTIVE_TOKENS"),
    )
    checks: list[dict[str, Any]] = report["checks"]
    return checks + [
        {"name": "model_descriptions", "ok": False, "detail": mistake}
        for mistake in find_model_mistakes(cfg)
    ]


def config_validate(
    json_output: bool = typer.Option(
        False, "--json", help="Output machine-readable JSON (for CI/automation)."
    ),
) -> None:
    """Validate the effective configuration and exit non-zero on any problem.

    Checks that settings.toml parses, the schema is sound (provider kind,
    permission tier, max_tokens), the configured model is consistent with the
    allowed_models guardrail, and the provider API key resolves. CI-friendly.
    """
    import tomllib

    paths = get_hachi_paths()
    checks: list[dict[str, Any]] = []

    # load_effective_config silently falls back to defaults on malformed TOML, so
    # parse the raw file here to surface syntax errors rather than hide them.
    toml_path = paths.global_config_toml
    saved: dict[str, Any] = {}
    bad_values: list[SettingsProblem] = []
    if toml_path.exists():
        try:
            with toml_path.open("rb") as handle:
                saved = tomllib.load(handle)
            checks.append({"name": "settings_toml_parses", "ok": True, "detail": str(toml_path)})
            bad_values = find_bad_values(saved)
            problems = bad_values + find_unknown_keys(saved)
            checks += [_failed_setting(problem, str(toml_path)) for problem in problems]
        except (OSError, UnicodeDecodeError, tomllib.TOMLDecodeError) as exc:
            checks.append(
                {
                    "name": "settings_toml_parses",
                    "ok": False,
                    "detail": f"parse error: {exc}",
                    "file": str(toml_path),
                }
            )
    else:
        checks.append(
            {"name": "settings_toml_parses", "ok": True, "detail": "no settings.toml (defaults)"}
        )

    # The other checks need settings that load, and each bad value is reported already.
    if not bad_values:
        checks += _check_environment_caps(saved.get("limits", {}))
        checks += _check_effective_config(paths)
    overall = all(c["ok"] for c in checks)
    result = {"ok": overall, "checks": checks}

    if json_output:
        # Plain print: Rich's console soft-wraps long JSON to terminal width.
        print(json.dumps(result, indent=2))
        raise typer.Exit(0 if overall else 1)

    console.print("[bold]Config validation[/bold]")
    for check in checks:
        mark = "[green]✓[/green]" if check["ok"] else "[red]✗[/red]"
        source = f" [dim]({escape(check['file'])})[/dim]" if "file" in check else ""
        console.print(
            f"  {mark} {escape(check['name'])}  [dim]{escape(check['detail'])}[/dim]{source}",
            soft_wrap=True,
        )
    verdict = "[green]Config OK[/green]" if overall else "[red]Hachi config has problems[/red]"
    console.print(f"\n{verdict}")
    raise typer.Exit(0 if overall else 1)


# Documented short config keys → their canonical nested path on ResolvedConfig.
# Keeping the friendly names as aliases avoids breaking existing docs and scripts
# while the canonical dotted keys remove the CLI/web/env tier-name drift.
_CONFIG_KEY_ALIASES = {
    "safety_tier": "permissions.tier",
    "max_tokens": "agent.max_tokens",
    "session_cost_cap_usd": "limits.max_session_cost_usd",
}
# What the keys of the "Ask before…" switches start with.
_SWITCHES = "permissions.ask_before."


def config_get(
    key: str | None = typer.Argument(None, help="Dot-separated key, e.g. provider.model."),
    as_json: bool = typer.Option(False, "--json", help="Emit as JSON."),
) -> None:
    """Show one or all effective configuration values.

    Pass a key (dot-separated) to show a single value, or omit to show all
    top-level settings.  Read-only: use config-set to change values.
    """
    with _exit_at_unusable_settings():
        cfg = load_effective_config()
    flat: dict[str, object] = {
        "provider.kind": cfg.provider.kind,
        "provider.model": cfg.provider.model,
        "provider.base_url": cfg.provider.base_url,
        "permissions.tier": cfg.permissions.tier,
        "agent.max_tokens": cfg.agent.max_tokens,
        "limits.max_session_cost_usd": cfg.limits.max_session_cost_usd,
        "workspace_dir": str(get_workspace_dir()),
        **{_SWITCHES + name: on for name, on in cfg.permissions.ask_before},
    }

    if key is not None:
        canonical = _CONFIG_KEY_ALIASES.get(key, key)
        if canonical not in flat:
            console.print(f"[red]Unknown key:[/red] {key!r}")
            known = sorted(flat) + sorted(_CONFIG_KEY_ALIASES)
            console.print(f"  Known keys: {', '.join(known)}")
            raise typer.Exit(1)
        value = flat[canonical]
        if as_json:
            print(json.dumps({key: value}))
        else:
            console.print(f"{key} = {value!r}")
        return

    if as_json:
        print(json.dumps(flat, default=str))
        return
    for k, v in sorted(flat.items()):
        console.print(f"[bold]{k}[/bold] = {v!r}")


def _save_tier(tier: str) -> str | None:
    """Save the tier where the permission gate reads it, and return what the user must know."""
    paths = get_hachi_paths()
    save_permission_tier(tier, paths=paths)
    return permissions_in_force(paths=paths).notice


def _switch_keys(cfg: ResolvedConfig) -> list[str]:
    return [_SWITCHES + name for name, _on in cfg.permissions.ask_before]


def _parse_tier(value: str) -> PermissionTier:
    if value not in {"sandbox", "guided", "unrestricted"}:
        console.print("[red]permission tier must be one of:[/red] sandbox, guided, unrestricted")
        raise typer.Exit(1)
    # The check above limits value to the three tiers.
    return cast("PermissionTier", value)


def _parse_token_limit(value: str) -> int:
    limit = int(value)
    if limit < 1:
        raise ValueError("a reply needs at least 1 token")
    return limit


def _set_switch(cfg: ResolvedConfig, key: str, value: str) -> None:
    """Turn the "Ask before…" switch that *key* names on or off."""
    if value not in ("true", "false"):
        raise ValueError("use true or false")
    setattr(cfg.permissions.ask_before, key.removeprefix(_SWITCHES), value == "true")


def _set_address(provider: ProviderSettings, base_url: str) -> str | None:
    """Change the address of *provider*, and say so if that drops its key or headers.

    An empty address stands for the provider's own.
    """
    from hachi.cli.wizard import normalize_base_url

    if base_url.strip():
        base_url = normalize_base_url(base_url)
    before = provider.model_copy()
    apply_connection_answers(provider, {"base_url": base_url}, kind_changed=False)
    credentials = [(p.api_key_env, p.api_key_ref, p.headers) for p in (before, provider)]
    if credentials[0] == credentials[1]:
        return None
    return (
        "The saved key and headers belong to the old address, so the provider no longer uses "
        "them. If the new server needs a key, set it with hachi quickstart."
    )


def _change_setting(cfg: ResolvedConfig, key: str, value: str) -> str | None:
    """Set the setting that the dotted *key* names, and return what the user must know."""
    if key.startswith("provider."):
        use_provider_in_force(cfg)
    if key == "provider.model":
        from hachi.core.llm import set_chat_model

        if not value.strip():
            raise ValueError("a model needs a name")
        return set_chat_model(cfg, value.strip())
    if key == "provider.base_url":
        return _set_address(cfg.provider, value)
    if key == "permissions.tier":
        cfg.permissions.tier = _parse_tier(value)
    elif key == "agent.max_tokens":
        cfg.agent.max_tokens = _parse_token_limit(value)
    elif key == "limits.max_session_cost_usd":
        cfg.limits.max_session_cost_usd = parse_cost_cap(value, key)
    elif key in _switch_keys(cfg):
        _set_switch(cfg, key, value)
    else:
        console.print(f"[red]Cannot set:[/red] {key!r}  (not a writable key)")
        console.print(
            "  Writable keys: provider.model, provider.base_url, permissions.tier "
            "(safety_tier), agent.max_tokens (max_tokens), limits.max_session_cost_usd "
            f"(session_cost_cap_usd), {', '.join(_switch_keys(cfg))}"
        )
        raise typer.Exit(1)
    return None


def config_set(
    key: str = typer.Argument(..., help="Dot-separated key, e.g. provider.model."),
    value: str = typer.Argument(..., help="New value (always stored as a string or parsed)."),
    as_json: bool = typer.Option(False, "--json", help="Emit result as JSON."),
) -> None:
    """Set a configuration value and persist it to settings.toml.

    Writable keys (canonical, with documented aliases):
      provider.model, provider.base_url,
      permissions.tier             (alias: safety_tier),
      permissions.ask_before.network_egress, permissions.ask_before.delete_files,
      agent.max_tokens             (alias: max_tokens),
      limits.max_session_cost_usd  (alias: session_cost_cap_usd).
    Changes take effect on the next ``hachi run``.
    """
    canonical = _CONFIG_KEY_ALIASES.get(key, key)
    new = _as_table(canonical, value)
    try:
        with (
            _exit_at_unusable_settings(),
            edit_saved_settings(get_hachi_paths(), replacing=new) as cfg,
        ):
            notice = _change_setting(cfg, canonical, value)
        if canonical == "permissions.tier":
            with _exit_at_unusable_settings():
                notice = _save_tier(value)
    except (ValueError, TypeError) as exc:
        console.print(f"[red]Invalid value for {key}:[/red] {escape(str(exc))}")
        raise typer.Exit(1) from exc

    if as_json:
        noted = {"notice": notice} if notice else {}
        print(json.dumps({"key": key, "value": value, "ok": True, **noted}))
        return
    console.print(f"[green]Set[/green] {key} = {value!r}")
    if notice:
        console.print(notice, style="yellow", markup=False)
    console.print("[dim]Restart the agent for changes to take effect.[/dim]")


def register(app: typer.Typer) -> None:
    """Add the config commands to the CLI app."""
    app.command()(config)
    app.command("config-validate")(config_validate)
    app.command("config-get")(config_get)
    app.command("config-set")(config_set)
