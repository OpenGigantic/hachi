"""First-run setup and the checks that run before a session starts."""

from __future__ import annotations

import sys
from typing import Any

import typer
from rich.console import Console
from rich.markup import escape
from rich.panel import Panel
from rich.prompt import Prompt

from hachi.cli.wizard import CUSTOM_ENDPOINT_KIND, PROVIDER_CATALOG, ProviderSpec
from hachi.core.config import (
    DEFAULT_MODEL,
    PROVIDER_KEY_URLS,
    InvalidCostCapError,
    OnboardingService,
    ResolvedConfig,
    SettingsFileError,
    default_api_key_env_for,
    default_model_for,
    find_ready_provider,
    get_hachi_paths,
    load_effective_config,
    load_saved_settings,
    persist_provider_api_key_with_fallback,
    resolve_enforced_caps,
    write_first_permissions,
)

console = Console()

_OLLAMA_BASE_URL = "http://127.0.0.1:11434/v1"


def _load_usable_settings(output: Console | None = None) -> ResolvedConfig:
    """Read the settings file, or stop the start and say what is wrong with it.

    Starting on the defaults instead would send prompts to another provider and drop
    the spending limits the file sets.

    Args:
        output: Where to say what is wrong. Defaults to stdout.

    Raises:
        typer.Exit: If the file can't be parsed or holds an invalid value, or if an
            environment variable holds a spending cap that Hachi can't enforce.
    """
    try:
        settings = load_saved_settings(get_hachi_paths())
        resolve_enforced_caps(settings.limits.model_dump())
        return settings
    except InvalidCostCapError as exc:
        (output or console).print(
            f"[bold red]Hachi can't enforce your spending cap.[/bold red]\n{escape(exc.detail)}.\n"
            "Change the variable or unset it, then start Hachi again.",
            soft_wrap=True,
        )
        raise typer.Exit(1) from exc
    except SettingsFileError as exc:
        (output or console).print(
            f"[bold red]Hachi can't use your settings file.[/bold red]\n{escape(exc.detail)}\n"
            "Fix the file, then check it with hachi config-validate. Or move it away to set up "
            "Hachi again. Hachi didn't change it.",
            soft_wrap=True,
        )
        raise typer.Exit(1) from exc


def _run_first_launch_setup() -> None:
    """Run the guided setup when a person starts Hachi before it is set up.

    A provider that can answer now, or a terminal nobody is at, skips this:
    ``_apply_quick_setup_if_needed`` covers both without asking.

    Raises:
        typer.Exit: If the user cancels, or an answer or the settings file can't be used.
    """
    if not (sys.stdin.isatty() and sys.stdout.isatty()):
        return
    _load_usable_settings()
    service = OnboardingService()
    if not service.needs_setup() or find_ready_provider(service):
        return

    from hachi.cli.wizard import run_setup_before_start

    try:
        run_setup_before_start(console, service)
    except KeyboardInterrupt:
        console.print("  Setup cancelled. Type [bold]hachi[/bold] to start over.")
        raise typer.Exit(130) from None
    except ValueError as exc:
        console.print(f"[red]Setup failed:[/red] {exc}")
        raise typer.Exit(1) from exc


def _apply_quick_setup_if_needed() -> None:
    """Silently apply a sensible default config on first run.

    Uses :func:`~hachi.core.config.find_ready_provider` to pick the first provider
    that has a key, or a running Ollama. Falls back to anthropic (the key may be
    missing; ``_pre_flight_check`` surfaces that).
    A provider the user chose, every other saved setting, and an existing permissions
    file stay as they are.

    Raises:
        typer.Exit: If the settings file can't be used.
    """
    permission_tier = _load_usable_settings().permissions.tier
    service = OnboardingService()
    if not service.needs_setup():
        write_first_permissions(get_hachi_paths(), permission_tier)
        return

    provider = find_ready_provider(service) or {
        "kind": "anthropic",
        "model": DEFAULT_MODEL,
        "api_key_env": "ANTHROPIC_API_KEY",
    }

    answers: dict[str, object] = {"provider": provider}
    if not get_hachi_paths().permissions_file.exists():
        answers["permission_tier"] = permission_tier
    service.apply_setup(service.build_tier_plan("lightning", answers))


def _save_key(kind: str, env_name: str, key: str) -> None:
    """Save a key the user typed the way the setup wizard does, and report where.

    The key goes to the OS secret store when it can, otherwise to the ``0600``
    ``config_dir/.env`` file, and is set for this process either way.
    """
    saved = persist_provider_api_key_with_fallback(
        kind, key, api_key_env=env_name, paths=get_hachi_paths()
    )
    console.print(
        f"[green]✓[/green] Saved [bold]{env_name}[/bold] to [cyan]{saved.location}[/cyan] "
        "and active for this session."
    )


def _alternative_providers(detected: dict[str, Any], current_kind: str) -> list[ProviderSpec]:
    """List the providers the recovery menu can switch to.

    These are the providers that ``hachi quickstart`` offers, minus the one that is
    already configured. Ollama comes first and only when its CLI is installed, then
    the providers with a free tier, then the rest in catalog order. A custom endpoint
    is left to ``hachi quickstart``, which asks for the URL and model it needs.
    """
    offered = [
        spec
        for spec in PROVIDER_CATALOG
        if spec.kind not in {current_kind, CUSTOM_ENDPOINT_KIND}
        and (spec.kind != "ollama" or detected.get("ollama_cli"))
    ]
    return sorted(offered, key=lambda spec: (spec.kind != "ollama", not spec.free_hint))


def _ask_key(env_name: str) -> str | None:
    """Ask for the key named *env_name* without echoing it.

    Returns *None* when input ends or the key is empty.
    """
    try:
        value = Prompt.ask(f"Paste your {env_name}", password=True)
    except (EOFError, KeyboardInterrupt):
        return None
    key = (value or "").strip()
    if not key:
        console.print("[red]No key entered. Setup stopped.[/red]")
        return None
    return key


def _switch_provider(service: OnboardingService, spec: ProviderSpec) -> bool:
    """Make *spec* the configured provider, asking for its key when it needs one.

    The provider comes from the user's pick, not from the keys in the environment,
    so a key for another provider can't override the choice (BB-344).
    ``apply_setup`` keeps every provider field a plan doesn't mention, so the plan
    resets the endpoint, headers, and key references itself. Otherwise the previous
    provider's would carry over and the new key could go to the old endpoint.

    Returns *False* when the user gives no key.
    """
    provider: dict[str, object] = {
        "kind": spec.kind,
        "model": default_model_for(spec.kind),
        "base_url": "",
        "headers": {},
        "api_key_env": "",
        "api_key_ref": "",
    }
    if spec.kind == "ollama":
        provider["base_url"] = _OLLAMA_BASE_URL
    else:
        env_name = default_api_key_env_for(spec.kind)
        portal = PROVIDER_KEY_URLS.get(spec.kind)
        if portal:
            console.print(f"Get a key: [link]{portal}[/link]")
        key = _ask_key(env_name)
        if key is None:
            return False
        _save_key(spec.kind, env_name, key)
        provider["api_key_env"] = env_name

    service.apply_setup(service.build_tier_plan("lightning", {"provider": provider}))
    console.print(f"[green]✓[/green] Switched to [bold]{spec.kind}[/bold].")
    return True


def _interactive_first_run_setup(env_name: str, provider_kind: str) -> bool:
    """Interactively collect an API key when running in a terminal.

    Called by ``_pre_flight_check`` when a key is missing and stdin is a TTY.
    Offers these paths in order:

    1. Type the key now. It is saved to the OS secret store, or to the ``0600``
       ``config_dir/.env`` file when the store is unavailable, and set for this
       session (BB-177).
    2. Switch to another provider from the ``hachi quickstart`` catalog, local
       Ollama and the free tiers first. A custom endpoint needs ``hachi quickstart``.
    3. Skip: return *False* and let ``_pre_flight_check`` abort the boot.

    Returns *True* if a key was accepted or another provider was configured.
    """
    service = OnboardingService()
    alternatives = _alternative_providers(service.detect_environment(), provider_kind)
    skip_number = len(alternatives) + 2

    console.print(
        "\n[bold yellow]You can still start now. Choose an option:[/bold yellow]\n"
        f"  [cyan]1[/cyan] Enter my [bold]{provider_kind}[/bold] API key now"
    )
    for number, spec in enumerate(alternatives, start=2):
        console.print(
            f"  [cyan]{number}[/cyan] Switch to: {spec.label} [dim]({spec.tagline})[/dim]"
        )
    console.print(f"  [cyan]{skip_number}[/cyan] Skip (I'll set the key manually)")
    console.print(
        "[dim]For a custom endpoint or a specific model, run[/dim] "
        "[bold]hachi quickstart[/bold][dim].[/dim]"
    )

    choices = [str(number) for number in range(1, skip_number + 1)]
    try:
        pick = Prompt.ask("Your choice", choices=choices, default="1")
    except (EOFError, KeyboardInterrupt):
        return False

    if pick == "1":
        key = _ask_key(env_name)
        if key is None:
            return False
        _save_key(provider_kind, env_name, key)
        return True

    index = int(pick) - 2
    if index < len(alternatives):
        return _switch_provider(service, alternatives[index])
    return False


def _pre_flight_check() -> bool:
    """Validate that the configured provider is ready to use.

    Runs **after** ``_apply_quick_setup_if_needed`` so the config is always
    present. Returns *True* when the provider is ready; prints a clear
    actionable banner and returns *False* when the API key is missing or the
    provider config is broken.

    When stdin is a TTY, offers an interactive recovery path so first-time
    users can paste their key without dropping to a shell.
    """
    from hachi.core.config import provider_requires_api_key

    cfg = load_effective_config()
    service = OnboardingService()
    api_key_env = getattr(cfg.provider, "api_key_env", None)
    base_url = getattr(cfg.provider, "base_url", None)
    if not provider_requires_api_key(cfg.provider.kind, base_url=base_url, api_key_env=api_key_env):
        return True
    ok, msg = service.validate_provider(kind=cfg.provider.kind, api_key_env=api_key_env)
    # validate_provider doesn't know a keyless endpoint or a key named by api_key_ref.
    if ok or not service.needs_provider_key():
        return True

    env_name = api_key_env or default_api_key_env_for(cfg.provider.kind) or "YOUR_API_KEY_ENV"
    provider_links: dict[str, str] = {
        "anthropic": "https://console.anthropic.com/settings/keys",
        "openai-compatible": "https://platform.openai.com/api-keys",
        "groq": "https://console.groq.com/keys",
        "together": "https://api.together.xyz/settings/api-keys",
        "deepseek": "https://platform.deepseek.com/api_keys",
        "openrouter": "https://openrouter.ai/keys",
        "gemini": "https://aistudio.google.com/",
    }
    link = provider_links.get(cfg.provider.kind, "")
    link_line = f"Get a key: [link]{link}[/link]\n" if link else ""

    # The onboarding panel must work in non-interactive/piped
    # contexts (CI, Docker, subprocess).  Use ``hachi secrets --set``
    # (cross-platform) instead of Unix-only ``export VAR=...`` so the guidance
    # is actionable on Windows where ``export`` does not exist.
    if sys.stdin.isatty():
        # TTY: show export as a convenient shell shorthand alongside the CLI.
        fix_cmd = (
            f"  hachi secrets --set {env_name}=<your-key>\n"
            f"  [dim]or set the env var:[/dim] [green]{env_name}=<your-key>[/green]"
        )
    else:
        # Non-TTY/piped: skip the shell env-var hint, which may not be applicable,
        # and we must not hang waiting for input.  Give the CLI command only.
        fix_cmd = f"  hachi secrets --set {env_name}=<your-key>"

    console.print(
        Panel(
            f"[bold red]API key missing. Hachi cannot start yet.[/bold red]\n\n"
            f"{msg}\n\n"
            f"[bold]Fix (one command):[/bold]\n"
            f"{fix_cmd}\n\n"
            f"{link_line}"
            f"Then start Hachi again.\n"
            f"Or run [bold]hachi quickstart[/bold] to choose a different provider.",
            title="[bold red]Not ready[/bold red]",
            border_style="red",
        )
    )

    # Interactive recovery: offer to collect the key right now when in a TTY.
    # In non-TTY contexts return False immediately; never hang on input.
    if sys.stdin.isatty():
        fixed = _interactive_first_run_setup(env_name, cfg.provider.kind)
        if fixed:
            cfg2 = load_effective_config()
            api_key_env2 = getattr(cfg2.provider, "api_key_env", None)
            ok2, _ = service.validate_provider(kind=cfg2.provider.kind, api_key_env=api_key_env2)
            return ok2

    return False
