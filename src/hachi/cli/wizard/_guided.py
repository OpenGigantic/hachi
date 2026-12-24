"""The guided setup flow that ``hachi quickstart`` and ``hachi init`` run."""

from __future__ import annotations

import sys
from collections.abc import Callable
from dataclasses import dataclass, replace
from pathlib import Path
from typing import TYPE_CHECKING, Any

from rich.console import Console
from rich.prompt import Prompt

from hachi.cli.frontend_build import find_frontend_dist
from hachi.cli.wizard._connect import _connect, _Connection
from hachi.cli.wizard._context import _ProviderChoice, _SetupInputs
from hachi.cli.wizard._menu import SelectOption, _supports_arrow_nav, select_option
from hachi.cli.wizard._providers import (
    CUSTOM_ENDPOINT_KIND,
    KEEP_CURRENT_PROVIDER,
    PROVIDER_CATALOG,
    _build_provider_options,
    _configured_provider_for_quickstart,
    _normalize_base_url,
    _prompt_custom_endpoint,
    _provider_label,
)
from hachi.cli.wizard._screen import _SetupScreen
from hachi.core.config import (
    HachiPaths,
    OnboardingService,
    ProviderProbeResult,
    default_api_key_env_for,
    find_chosen_provider,
    find_ready_provider,
    get_hachi_paths,
    load_saved_settings,
    parse_cost_cap,
    permissions_in_force,
    probe_provider_connection,
)
from hachi.core.security import TIER_DESCRIPTIONS

if TYPE_CHECKING:
    from hachi.core.config import ProviderSettings

SAFETY_OPTIONS: tuple[SelectOption, ...] = (
    SelectOption(
        value="sandbox",
        label="Sandbox",
        description=TIER_DESCRIPTIONS["sandbox"].summary,
    ),
    SelectOption(
        value="guided",
        label="Guided",
        description=TIER_DESCRIPTIONS["guided"].summary,
        badge="recommended",
    ),
    SelectOption(
        value="unrestricted",
        label="Unrestricted",
        description=TIER_DESCRIPTIONS["unrestricted"].summary,
    ),
)


@dataclass
class WizardResult:
    """Structured outcome returned by :func:`run_guided_setup`."""

    provider_kind: str
    model: str
    permission_tier: str
    verified: bool
    key_storage: str
    next_action: str = "exit"
    base_url: str | None = None


def _parse_cost_cap(raw: str) -> float | None:
    cleaned = raw.strip().lstrip("$").strip().lower()
    if not cleaned or cleaned in {"none", "off", "0", "unlimited", "skip"}:
        return None
    return parse_cost_cap(cleaned, "The spending limit") or None


@dataclass(frozen=True, slots=True)
class _SafetyChoice:
    """The safety tier, and the folders a guided tier may use."""

    tier: str
    allowed_paths: list[str] | None
    is_new: bool = True
    """Whether the person chose it now, instead of the tier in force before."""


def run_guided_setup(
    *,
    console: Console | None = None,
    service: OnboardingService | None = None,
    paths: HachiPaths | None = None,
    provider: str | None = None,
    model: str | None = None,
    base_url: str | None = None,
    tier: str | None = None,
    yes: bool = False,
    skip_verify: bool = False,
    probe_fn: Callable[..., ProviderProbeResult] = probe_provider_connection,
    interactive_arrows: bool | None = None,
) -> WizardResult:
    """Ask what Hachi needs for a first message, and save it.

    With arrow keys, that is the provider and its key; access and the spending
    limit start at safe values the user can change on the last screen. Without
    them, such as in a simple terminal, each setting is a plain prompt. With
    ``yes``, nothing is asked.
    """
    out = console or Console()
    resolved_paths = paths if paths is not None else get_hachi_paths()
    svc = service if service is not None else OnboardingService(paths=resolved_paths)
    detected = svc.detect_environment()

    inputs = _SetupInputs(
        console=out,
        service=svc,
        paths=resolved_paths,
        detected=detected,
        model=model,
        yes=yes,
        skip_verify=skip_verify,
        interactive_arrows=interactive_arrows,
        probe_fn=probe_fn,
    )
    return _run_setup(inputs, provider, base_url, tier)


def run_setup_before_start(console: Console, service: OnboardingService) -> WizardResult:
    """Run the guided setup on the way into a session, which starts when it ends."""
    inputs = _SetupInputs(
        console=console,
        service=service,
        paths=service.paths,
        detected=service.detect_environment(),
        model=None,
        yes=False,
        skip_verify=False,
        interactive_arrows=None,
        probe_fn=probe_provider_connection,
        starting_hachi=True,
    )
    return _run_setup(inputs, provider=None, base_url=None, tier=None)


def _run_setup(
    inputs: _SetupInputs, provider: str | None, base_url: str | None, tier: str | None
) -> WizardResult:
    """Ask each question, save the answers, and show what was set up."""
    use_menus = not inputs.yes and (
        _supports_arrow_nav() if inputs.interactive_arrows is None else inputs.interactive_arrows
    )
    inputs = replace(inputs, full_screen=use_menus and inputs.console.is_terminal)
    with _SetupScreen(inputs.console, full_screen=inputs.full_screen) as screen:
        choice = _choose_provider(inputs, provider, base_url, screen)
        connection = _connect(inputs, choice, screen)
        screen.answer("Model", *_describe_model(connection))
        if key_status := _describe_key(choice, connection):
            screen.answer("API key", *key_status)

        safety, session_cap = _starting_limits(inputs, tier)
        next_action = "run" if inputs.starting_hachi else "exit"
        if use_menus:
            while True:
                screen.answer("Access", *_describe_access(safety.tier))
                screen.answer("Spending", *_describe_cap(session_cap))
                screen.review()
                inputs.console.print()
                try:
                    next_action = _ask_next_action(inputs, can_customize=True)
                except KeyboardInterrupt:
                    if connection.entered_key:
                        inputs.console.print("  The key you entered stays saved.")
                    raise
                if next_action != "customize":
                    break
                safety = _choose_safety(inputs, None, safety.tier, screen)
                session_cap = _ask_budget(inputs, screen)
        elif not inputs.yes:
            safety = _choose_safety(inputs, tier, safety.tier, screen)
            if connection.kind != "ollama":
                session_cap = _ask_budget(inputs, screen)

    _save_setup(inputs, choice, connection, safety, session_cap)
    screen.answer("Access", *_describe_access(safety.tier))
    screen.answer("Spending", *_describe_cap(session_cap))
    screen.print_summary("[green]✓[/green] Hachi is ready!")
    if next_action == "exit":
        inputs.console.print(
            "\n  [dim]Type[/dim] hachi [dim]to start, or[/dim] hachi quickstart "
            "[dim]to change these.[/dim]\n"
        )

    return WizardResult(
        provider_kind=connection.kind,
        model=connection.model,
        permission_tier=safety.tier,
        verified=connection.verified,
        key_storage=connection.key_storage,
        next_action=next_action,
        base_url=connection.base_url,
    )


def _starting_limits(inputs: _SetupInputs, tier: str | None) -> tuple[_SafetyChoice, float | None]:
    """Return the access and session spending limit to start from.

    A flag comes first, then the tier in force and the saved limit, then guided access
    with no limit.
    """
    chosen_tier = _parse_tier(tier)
    is_new = bool(chosen_tier) or not inputs.paths.permissions_file.exists()
    if not is_new:
        chosen_tier = permissions_in_force(paths=inputs.paths).tier
    if not inputs.paths.global_config_toml.exists():
        return _SafetyChoice(chosen_tier or "guided", None, is_new), None
    config = load_saved_settings(inputs.paths)
    return (
        _SafetyChoice(chosen_tier or str(config.permissions.tier), None, is_new),
        config.limits.max_session_cost_usd,
    )


def _parse_tier(tier: str | None) -> str:
    """Return the tier named by a flag, or "" when there is none."""
    chosen = (tier or "").strip().lower()
    if chosen and chosen not in {option.value for option in SAFETY_OPTIONS}:
        raise ValueError(f"Invalid safety tier '{tier}'. Must be sandbox, guided, or unrestricted.")
    return chosen


def _describe_model(connection: _Connection) -> tuple[str, str]:
    label = _provider_label(connection.kind)
    if connection.kind == "openai-compatible" and connection.base_url:
        label = connection.base_url
    return label, connection.model


def _describe_key(choice: _ProviderChoice, connection: _Connection) -> tuple[str, str] | None:
    """Say whether there is a key and where it is, or None when the provider needs none."""
    if choice.kept is not None:
        # Nothing was checked this time, so say only what the settings hold.
        has_key = choice.kept.api_key_env or choice.kept.api_key_ref
        return ("Unchanged", "From your saved settings") if has_key else None
    env_name = default_api_key_env_for(connection.kind)
    no_key = connection.key_storage == "none"
    if not env_name or (no_key and connection.is_custom):
        return None
    if no_key:
        return "[yellow]Not set[/yellow]", f"Add it with hachi secrets --set {env_name}=<key>"
    status = "[green]✓[/green] Working" if connection.verified else "Not checked"
    if connection.key_storage == "existing":
        return status, "Found on this computer"
    if connection.key_storage == "keyring":
        store = {"win32": "Windows Credential Manager", "darwin": "macOS Keychain"}
        return status, f"Saved in {store.get(sys.platform, 'the system keyring')}"
    return status, "Saved in Hachi's private .env file"


def _describe_access(tier: str) -> tuple[str, str]:
    option = next(option for option in SAFETY_OPTIONS if option.value == tier)
    return option.label, option.description


def _describe_cap(session_cap: float | None) -> tuple[str, str]:
    return ("No limit", "") if session_cap is None else (f"${session_cap:.2f}", "Per session")


def _choose_provider(
    inputs: _SetupInputs, provider: str | None, base_url: str | None, screen: _SetupScreen
) -> _ProviderChoice:
    """Take the provider from the flags, the environment, or a menu."""
    console = inputs.console
    screen.step(
        "Choose the model provider Hachi will use",
        "No API key yet? Google Gemini has a free tier, and Ollama runs on this computer.",
    )

    valid_kinds = {spec.kind for spec in PROVIDER_CATALOG}
    chosen_kind = (provider or "").strip().lower()
    if chosen_kind and chosen_kind not in valid_kinds:
        raise ValueError(
            f"Unknown provider '{provider}'. Choose one of: {', '.join(sorted(valid_kinds))}."
        )
    if base_url:
        chosen_kind = _provider_at_an_address(chosen_kind)

    current_provider = None if chosen_kind else _find_current_provider(inputs)
    model: str | None = None
    if not chosen_kind:
        if inputs.yes and current_provider is not None:
            chosen_kind = KEEP_CURRENT_PROVIDER
        elif inputs.yes:
            best = find_ready_provider(inputs.service) or {"kind": "anthropic"}
            chosen_kind, model = best["kind"], best.get("model")
            console.print(f"  [green]✓[/green] Auto-selected [bold]{chosen_kind}[/bold]")
        else:
            provider_options, default_idx = _build_provider_options(
                inputs.detected, current_provider
            )
            chosen_kind = select_option(
                console,
                "Choose a provider",
                provider_options,
                default_index=default_idx,
                interactive_arrows=inputs.interactive_arrows,
            )

    kept_provider: Any = None
    if chosen_kind == KEEP_CURRENT_PROVIDER and current_provider is not None:
        kept_provider = current_provider
        chosen_kind = str(kept_provider.kind)
        console.print(
            f"  [green]✓[/green] Keeping [bold]{chosen_kind}[/bold] "
            f"([cyan]{inputs.model or kept_provider.model}[/cyan])"
        )

    # "Custom / self-hosted" is collected here, then folded into the ordinary
    # openai-compatible flow so the rest of setup is identical.
    custom_base_url = _normalize_base_url(base_url) if base_url else None
    if chosen_kind == CUSTOM_ENDPOINT_KIND:
        custom_base_url, model = _resolve_custom_endpoint(inputs, base_url)
        chosen_kind = "openai-compatible"

    return _ProviderChoice(
        kind=chosen_kind,
        kept=kept_provider,
        custom_base_url=custom_base_url,
        model=model,
    )


def _find_current_provider(inputs: _SetupInputs) -> ProviderSettings | None:
    """Return the provider to keep or to offer first, for a person who named none.

    With ``--yes``, that is the one the person chose before (BB-604). The menu offers a
    provider only if it can answer, and not to someone who named a model.
    """
    if inputs.yes:
        return find_chosen_provider(inputs.service)
    if inputs.model:
        return None
    return _configured_provider_for_quickstart(inputs.service, inputs.paths)


def _provider_at_an_address(kind: str) -> str:
    """Return the provider to set up when --base-url names a server.

    Raises:
        ValueError: If *kind* has one address of its own.
    """
    if kind in {"", "openai-compatible"}:
        return CUSTOM_ENDPOINT_KIND
    if kind not in {CUSTOM_ENDPOINT_KIND, "ollama"}:
        raise ValueError(
            f"--base-url doesn't go with --provider {kind}. Use --provider custom for a server "
            "with an OpenAI-compatible API, or --provider ollama."
        )
    return kind


def _resolve_custom_endpoint(inputs: _SetupInputs, base_url: str | None) -> tuple[str, str | None]:
    """Take the custom endpoint from --base-url, or ask for it."""
    if base_url:
        return _normalize_base_url(base_url), (inputs.model or "").strip() or None
    if inputs.yes:
        raise ValueError(
            "The custom provider needs an endpoint. Pass --base-url, e.g. "
            "--provider custom --base-url http://127.0.0.1:1234/v1 --model <model-id>."
        )
    return _prompt_custom_endpoint(inputs.console)


def _choose_safety(
    inputs: _SetupInputs, tier: str | None, default_tier: str, screen: _SetupScreen
) -> _SafetyChoice:
    """Pick the safety tier, and the allowed folders for the guided tier."""
    console = inputs.console
    screen.step("Access", "Hachi checks this before every action. The model can't change it.")

    chosen_tier = _parse_tier(tier)
    if not chosen_tier:
        chosen_tier = select_option(
            console,
            "What may Hachi do on this computer?",
            list(SAFETY_OPTIONS),
            default_index=[option.value for option in SAFETY_OPTIONS].index(default_tier),
            interactive_arrows=inputs.interactive_arrows,
        )

    allowed_paths: list[str] | None = None
    if chosen_tier == "guided":
        home = Path.home()
        console.print(f"  [dim]Default: Desktop, Downloads, and Documents in {home}[/dim]")
        folder_input = Prompt.ask(
            "  Folders [dim](comma-separated, Enter for the default)[/dim]",
            default="",
            show_default=False,
            console=console,
        ).strip()
        if folder_input:
            allowed_paths = [p.strip() for p in folder_input.split(",") if p.strip()]
    return _SafetyChoice(tier=chosen_tier, allowed_paths=allowed_paths)


def _ask_budget(inputs: _SetupInputs, screen: _SetupScreen) -> float | None:
    """Ask for a spending limit per session; None means no limit."""
    screen.step("Spending limit", "Hachi checks it before every model call.")
    while True:
        cap_raw = Prompt.ask(
            "  US dollars per session [dim](such as 2.00, Enter for no limit)[/dim]",
            default="",
            show_default=False,
            console=inputs.console,
        ).strip()
        if not cap_raw:
            return None
        try:
            return _parse_cost_cap(cap_raw)
        except ValueError:
            inputs.console.print(
                "  [yellow]Enter a positive number, such as 1.50, or press Enter.[/yellow]"
            )


def _save_setup(
    inputs: _SetupInputs,
    choice: _ProviderChoice,
    connection: _Connection,
    safety: _SafetyChoice,
    session_cap: float | None,
) -> None:
    """Write the provider, safety tier, folders, and spending limit in one plan."""
    answers: dict[str, Any] = {
        "provider": _build_provider_payload(choice, connection),
        "limits": {"max_session_cost_usd": session_cap},
    }
    if safety.is_new:
        answers["permission_tier"] = safety.tier
    if safety.allowed_paths is not None:
        answers["allowed_paths"] = safety.allowed_paths

    plan_payload = inputs.service.build_tier_plan("recommended", answers)
    inputs.service.apply_setup(plan_payload)


def _build_provider_payload(choice: _ProviderChoice, connection: _Connection) -> dict[str, Any]:
    """Build the provider section that the setup plan writes to settings.toml."""
    if choice.kept is not None:
        # Setup keeps every field that a plan leaves out: the address, the key's name, and
        # the headers.
        return {"model": connection.model}
    conventional_env = default_api_key_env_for(connection.kind) or None
    if connection.is_custom:
        # Only claim the conventional OPENAI_API_KEY when the user actually gave a
        # key. Otherwise a keyless local server would inherit a real OpenAI key that
        # happens to be exported in their environment.
        conventional_env = conventional_env if connection.entered_key else None

    return {
        "kind": connection.kind,
        "model": connection.model,
        "api_key_env": conventional_env,
        # A key for any address but the provider's own is found only by reference.
        "api_key_ref": conventional_env if connection.entered_key else None,
        "base_url": connection.base_url,
    }


def _ask_next_action(inputs: _SetupInputs, *, can_customize: bool = False) -> str:
    """Offer to open the web UI, start the TUI, or exit, on an interactive terminal."""
    if inputs.yes or not _supports_arrow_nav():
        return "exit"

    # With no build, opening the web UI would point the browser at a URL that serves
    # nothing, so the TUI is the way in and it takes the first slot and the default.
    options = [
        SelectOption("run", "Start Hachi TUI now", "Chat in this terminal", group="Start"),
        SelectOption("exit", "Finish", "Save and go back to the shell", group="Or"),
    ]
    if inputs.starting_hachi:
        options = [SelectOption("run", "Start Hachi", "Save and chat", group="Start")]
    elif find_frontend_dist() is not None:
        options.insert(
            0,
            SelectOption("serve", "Open web UI", "Chat in your browser", group="Start"),
        )
    if can_customize:
        before_exit = len(options) if inputs.starting_hachi else -1
        options.insert(
            before_exit,
            SelectOption("customize", "Change settings", "Access and spending limit", group="Or"),
        )
    return select_option(
        inputs.console,
        "What next?",
        options,
        default_index=0,
        interactive_arrows=inputs.interactive_arrows,
    )
