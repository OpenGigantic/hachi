"""The connection step of the guided setup: collect credentials and verify the provider live."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from difflib import get_close_matches

from rich.markup import escape
from rich.padding import Padding
from rich.prompt import Confirm, Prompt

from hachi.cli.wizard._context import _ProviderChoice, _SetupInputs
from hachi.cli.wizard._menu import SelectOption, select_option
from hachi.cli.wizard._providers import (
    CUSTOM_ENDPOINT_KIND,
    _build_provider_options,
    _prompt_custom_endpoint,
    _provider_label,
)
from hachi.cli.wizard._screen import _SetupScreen
from hachi.cli.wizard._secret import read_secret
from hachi.core.config import (
    PROVIDER_KEY_URLS,
    default_model_for,
    forget_provider_api_key,
    key_variable_for,
    persist_provider_api_key_with_fallback,
)

_KEY_REJECTED = (401, 403)
# How many names to show when a provider doesn't have the model.
_SHOWN_MODELS = 8


@dataclass(frozen=True, slots=True)
class _Connection:
    """What step 2 settled: the provider to save and how its key was handled."""

    kind: str
    model: str
    base_url: str | None
    is_custom: bool
    key_storage: str
    verified: bool
    entered_key: bool
    """Whether the user typed a key in step 2's last attempt."""


def _connect(inputs: _SetupInputs, choice: _ProviderChoice, screen: _SetupScreen) -> _Connection:
    """Use the kept provider, or find a key and probe until settled."""
    attempt = _ConnectionAttempt(inputs, choice, screen)
    if choice.kept is not None:
        attempt.use_saved_credentials()
    else:
        attempt.verify_until_settled()
    attempt.ensure_custom_model()
    return attempt.result()


class _ConnectionAttempt:
    """The provider settings step 2 works on, updated as the user retries or switches.

    The key the user types stays on this object, which step 2 alone holds; the
    result carries only whether one was entered.
    """

    def __init__(self, inputs: _SetupInputs, choice: _ProviderChoice, screen: _SetupScreen) -> None:
        self._inputs = inputs
        self._screen = screen
        self._kind = choice.kind
        self._is_custom = choice.custom_base_url is not None and choice.kind != "ollama"
        self._base_url = choice.custom_base_url
        self._key_storage = "none"
        self._verified = False
        self._raw_key: str | None = None
        # BB-121: set when the user chose "Try again or enter another key", so the next
        # iteration always prompts for a key instead of trusting a saved one.
        self._force_key_prompt = False
        if choice.kept is not None:
            self._base_url = getattr(choice.kept, "base_url", None)
            self._model = (inputs.model or "").strip() or str(choice.kept.model)
        elif self._is_custom:
            # Deliberately no provider default here: "gpt-4o-mini" is api.openai.com's
            # model, not whatever a local server serves. Leaving it blank lets the probe
            # fill it in from /v1/models.
            self._model = (inputs.model or "").strip() or choice.model or ""
        else:
            self._model = (
                (inputs.model or "").strip() or choice.model or default_model_for(self._kind)
            )

    def result(self) -> _Connection:
        """Return what step 2 settled."""
        return _Connection(
            kind=self._kind,
            model=self._model,
            base_url=self._base_url,
            is_custom=self._is_custom,
            key_storage=self._key_storage,
            verified=self._verified,
            entered_key=bool(self._raw_key),
        )

    @property
    def _key_variable(self) -> str:
        """The variable for the key, which depends on the address that the user gives."""
        return key_variable_for(self._kind, self._base_url)

    def use_saved_credentials(self) -> None:
        """Keep the provider already in settings.toml, with its saved key."""
        self._key_storage = "existing"
        self._verified = True
        self._inputs.console.print("  [green]✓[/green] Using the saved provider credentials.")

    def verify_until_settled(self) -> None:
        """Collect credentials and probe until the probe passes or the user moves on."""
        inputs = self._inputs
        while True:
            label = _provider_label(self._kind, is_custom=self._is_custom)
            self._screen.step(f"Connect to {label}")
            self._raw_key = None
            self._collect_credentials()

            # BB-121: the forced prompt has now been shown (or skipped), so a later
            # iteration goes back to trusting a saved key.
            self._force_key_prompt = False

            # Live verification (unless --yes / --skip-verify or user skipped entering a key).
            # A custom endpoint is probed even without a key: "no auth" is the normal
            # case for a local server, and verifying reachability is the whole point.
            has_cred = (
                self._is_custom
                or self._kind == "ollama"
                or bool(self._raw_key)
                or self._key_storage == "existing"
            )
            if inputs.skip_verify or inputs.yes or not has_cred:
                if (
                    not has_cred
                    and not inputs.yes
                    and not Confirm.ask(
                        "  Continue setup without an API key?", default=True, console=inputs.console
                    )
                ):
                    continue
                self._persist_key()
                return

            with inputs.console.status(f"Checking {label}..."):
                probe = inputs.probe_fn(
                    kind=self._kind,
                    api_key=self._raw_key,
                    api_key_env=None if self._is_custom else self._key_variable or None,
                    base_url=self._base_url,
                )

            if probe.ok:
                self._verified = True
                inputs.console.print(f"  [green]✓[/green] {probe.message}")
                self._persist_key()
                self._choose_server_model(probe.models)
                if not probe.lists_model(self._model):
                    self._replace_missing_model(probe.models)
                return

            reason = probe.message.replace(f" {self._kind} ", f" {label} ")
            message = f"[red]✗[/red] {reason}"
            inputs.console.print(Padding(message, (0, 2, 1, 2)), highlight=False)
            if not self._recover():
                # Only the provider can say that a key is wrong, so one it never saw is kept.
                if probe.status_code not in _KEY_REJECTED:
                    self._persist_key()
                return

    def ensure_custom_model(self) -> None:
        """Ask for a model id when a custom endpoint advertised none."""
        if not self._is_custom or self._model:
            return
        if self._inputs.yes:
            raise ValueError("The custom provider needs a model id. Pass --model <model-id>.")
        self._model = Prompt.ask(
            "  Model id [dim](the server did not advertise one)[/dim]",
            default="",
            show_default=False,
            console=self._inputs.console,
        ).strip()
        if not self._model:
            raise ValueError(
                "A model id is required for a custom endpoint. Run `hachi quickstart` "
                "again once you know the model name your server serves."
            )

    def _collect_credentials(self) -> None:
        """Set the Ollama endpoint, take an optional key for a custom endpoint, or find a key."""
        console = self._inputs.console
        if self._kind == "ollama":
            self._base_url = self._base_url or "http://127.0.0.1:11434/v1"
            if not self._inputs.yes:
                console.print(f"  Ollama endpoint: [cyan]{self._base_url}[/cyan]")
        elif self._is_custom:
            # A self-hosted endpoint normally has no auth at all, so the key is
            # optional here. Never fall through to validate_provider(): it would
            # pick up OPENAI_API_KEY, which belongs to api.openai.com and must not
            # be sent to somebody's local server.
            console.print(f"  Endpoint: [cyan]{self._base_url}[/cyan]")
            if not self._inputs.yes:
                console.print("  [dim]Press Enter alone for a local server with no key.[/dim]")
                entered = self._ask_hidden("API key [dim](optional)[/dim]")
                if entered:
                    self._take_key(entered)
        else:
            self._collect_api_key()

    def _collect_api_key(self) -> None:
        """Use a saved key, or show where to get one and ask for it."""
        console = self._inputs.console
        key_ok, key_msg = self._inputs.service.validate_provider(
            kind=self._kind, api_key_env=self._key_variable
        )
        # BB-121: after a failed probe the user asked to re-enter the key, so the
        # saved one must not short-circuit the prompt even if a store could not be
        # cleared (a locked keyring, or a key held by another process).
        if key_ok and not self._force_key_prompt:
            console.print(f"  [green]✓[/green] {key_msg}")
            self._key_storage = "existing"
            return
        if self._inputs.yes:
            console.print(f"  [yellow]⚠[/yellow] {key_msg}")
            return

        portal = PROVIDER_KEY_URLS.get(self._kind, "")
        if portal:
            console.print(f"  [dim]Get a key[/dim]  [link={portal}][cyan]{portal}[/cyan][/link]")
        # BB-121: a retry is about the key, not the endpoint, so do not make the
        # user re-answer the base URL they just supplied.
        if self._kind == "openai-compatible" and not self._force_key_prompt:
            custom_url = Prompt.ask(
                "  Custom base URL [dim](Enter for OpenAI default)[/dim]",
                default="",
                show_default=False,
                console=console,
            ).strip()
            if custom_url:
                self._base_url = custom_url

        entered = self._ask_for_key()
        if entered:
            self._take_key(entered)
        else:
            console.print(
                f"  [yellow]⚠[/yellow] Skipped key entry. You can set it later with "
                f"[bold]hachi secrets --set {self._key_variable}=<key>[/bold]"
            )

    def _ask_for_key(self) -> str:
        """Ask for the provider's key, and return "" when the user skips it."""
        if self._inputs.full_screen:
            self._inputs.console.print(
                "  [dim]Checked before it is saved. Press Enter alone to skip.[/dim]\n"
            )
            return self._ask_hidden("[bold]API key[/bold]")
        entered = self._ask_hidden(
            f"Paste [bold]{self._key_variable}[/bold] [dim](hidden; Enter to skip)[/dim]"
        )
        if entered:
            return entered
        # This prompt shows nothing, so a paste the terminal dropped looks exactly
        # like an empty Enter. Offer one retry with the key visible before treating
        # the key as skipped.
        return Prompt.ask(
            f"  No key seen. Paste [bold]{self._key_variable}[/bold] "
            "[dim](shown as you type; Enter to skip)[/dim]",
            default="",
            show_default=False,
            console=self._inputs.console,
        ).strip()

    def _ask_hidden(self, label: str) -> str:
        """Read a secret, with a dot per character when the terminal allows it."""
        if self._inputs.full_screen:
            return read_secret(self._inputs.console, label)
        return Prompt.ask(
            f"  {label}",
            password=True,
            default="",
            show_default=False,
            console=self._inputs.console,
        ).strip()

    def _take_key(self, key: str) -> None:
        """Keep the key on this attempt, and say it arrived without echoing it."""
        self._raw_key = key
        self._inputs.console.print(
            f"  [green]✓[/green] Received [bold]{self._key_variable}[/bold]. "
            "Checking it before saving."
        )

    def _persist_key(self) -> None:
        """Store the key unless the provider rejected it, and report where it went."""
        key = self._raw_key
        if not key:
            return
        persist_res = persist_provider_api_key_with_fallback(
            self._kind,
            key,
            api_key_env=self._key_variable,
            paths=self._inputs.paths,
        )
        self._key_storage = persist_res.storage
        self._inputs.console.print(
            f"  [green]✓[/green] Saved [bold]{self._key_variable}[/bold] to "
            f"[cyan]{persist_res.location}[/cyan]"
        )

    def _choose_server_model(self, models: Sequence[str]) -> None:
        """Take a model from the ones a custom endpoint or local Ollama reports."""
        # A custom endpoint can advertise its models; use them when the user
        # did not name one.
        if self._is_custom and not self._model and models:
            self._model = self._pick_model(
                models,
                title="Select a model",
                description="offered by the server",
                confirmation="Using model",
            )
        # For Ollama, let the user pick from models actually pulled on their machine.
        if self._kind == "ollama" and models and self._model not in models:
            self._model = self._pick_model(
                models,
                title="Select an installed Ollama model",
                description="installed locally",
                confirmation="Using local model",
            )

    def _replace_missing_model(self, models: Sequence[str]) -> None:
        """Ask for another model, because the provider no longer has this one (BB-478)."""
        similar = get_close_matches(self._model, models, n=_SHOWN_MODELS, cutoff=0.0)
        self._inputs.console.print(
            f"  [yellow]⚠[/yellow] The provider doesn't offer [bold]{escape(self._model)}[/bold]. "
            f"Some that it has: {escape(', '.join(similar))}"
        )
        self._model = Prompt.ask("  Model id", default=similar[0], console=self._inputs.console)

    def _pick_model(
        self, models: Sequence[str], *, title: str, description: str, confirmation: str
    ) -> str:
        """Use the only model offered, or let the user pick from the first ten."""
        if len(models) == 1:
            self._inputs.console.print(
                f"  [green]✓[/green] {confirmation} [bold]{models[0]}[/bold]"
            )
            return models[0]
        model_opts = [SelectOption(value=m, label=m, description=description) for m in models[:10]]
        return select_option(
            self._inputs.console,
            title,
            model_opts,
            default_index=0,
            interactive_arrows=self._inputs.interactive_arrows,
        )

    def _recover(self) -> bool:
        """Ask what to do after a failed probe; return True to try again."""
        recovery = select_option(
            self._inputs.console,
            "What next?",
            [
                SelectOption("retry", "Try again or enter another key"),
                SelectOption("switch", "Choose another provider"),
                SelectOption("skip", "Continue without checking"),
            ],
            default_index=0,
            interactive_arrows=self._inputs.interactive_arrows,
        )
        if recovery == "retry":
            self._forget_rejected_key()
            return True
        if recovery == "switch":
            self._switch_provider()
            return True
        return False

    def _forget_rejected_key(self) -> None:
        """Clear the key the provider rejected, so the next attempt asks for a new one."""
        # BB-121: clear every store, including os.environ. validate_provider()
        # also reads the OS keyring, so a rejected key left there makes the
        # next iteration report "API key found (keyring)" and skip the prompt,
        # and the user can't recover inside quickstart (issue #196).
        # BB-171: nothing is written before the probe, so the rejected key may
        # only ever have existed on this attempt.
        entered, name = bool(self._raw_key), self._key_variable
        self._raw_key = None
        cleared = (
            forget_provider_api_key(self._kind, api_key_env=name, paths=self._inputs.paths)
            if name
            else []
        )
        if entered:
            cleared.insert(0, "this attempt")
        if cleared:
            self._inputs.console.print(
                f"  [dim]Cleared the rejected [bold]{name}[/bold] from {', '.join(cleared)}.[/dim]"
            )
        self._key_storage = "none"
        self._force_key_prompt = True

    def _switch_provider(self) -> None:
        """Let the user pick another provider and start its connection over."""
        provider_options, default_idx = _build_provider_options(self._inputs.detected)
        kind = select_option(
            self._inputs.console,
            "Choose a provider",
            provider_options,
            default_index=default_idx,
            interactive_arrows=self._inputs.interactive_arrows,
        )
        if kind == CUSTOM_ENDPOINT_KIND:
            self._base_url, custom_model = _prompt_custom_endpoint(self._inputs.console)
            self._kind = "openai-compatible"
            self._is_custom = True
            self._model = (self._inputs.model or "").strip() or custom_model
        else:
            self._kind = kind
            self._model = default_model_for(kind)
            self._base_url = None
            self._is_custom = False
        self._key_storage = "none"
