"""Opt-in macOS pure-vision desktop automation CLI (`hachi desktop`).

Jarvis is Hachi's optional macOS Computer Use companion package: install the
signed helper bundle (and optional Piper Jarvis voice) with
``hachi desktop install``, inspect readiness with ``hachi desktop status``,
and run pure-vision Liquid Glass desktop automation with inline narration and
live ``"Jarvis, ..."`` wake-word steering via ``hachi desktop run``.
"""

from __future__ import annotations

import json
import sys
import tempfile
import time
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal

import typer
from rich.console import Console
from rich.panel import Panel

from hachi.core.agent import ExecutionLoop, ToolRegistry
from hachi.core.config import ResolvedConfig, get_hachi_paths, load_effective_config
from hachi.core.devices import (
    AppleOrbState,
    AppleSpeechConfig,
    AppleSpeechError,
    AppleSpeechListener,
    DesktopApprovalScope,
    DesktopSessionConfig,
    DesktopVisionError,
    DesktopVisionPipeTransport,
    DesktopVisionSession,
    InMemoryReceiptSink,
    JarvisBundleError,
    JarvisInstallOptions,
    JarvisSteeringCoordinator,
    JarvisVoiceCompanion,
    PiperSpeechConfig,
    PiperSpeechSynthesizer,
    install_jarvis_bundle,
    is_natural_narration,
    probe_desktop_environment,
    read_jarvis_bundle_manifest,
    recommend_reasoning_effort,
    resolve_desktop_helper_path,
    set_desktop_overlay_state,
    summarize_spoken_reply,
    uninstall_jarvis_bundle,
)
from hachi.core.llm import BaseLLMClient, CostTracker, Message, create_llm_client
from hachi.core.memory import MemoryManager
from hachi.core.security import PermissionGate, create_default_secret_store
from hachi.gateway.workspace import get_permissions_file
from hachi.tools.desktop_tools import register_desktop_tools

if TYPE_CHECKING:
    from collections.abc import Sequence

desktop_app = typer.Typer(
    help=(
        "Opt-in macOS pure-vision desktop automation powered by Jarvis "
        "(Hachi's Computer Use companion package)."
    ),
    no_args_is_help=True,
)
console = Console()

_DESKTOP_SYSTEM_PROMPT = (
    "You are Hachi partnered with Jarvis, your macOS Computer Use companion, operating a "
    "real macOS desktop using only the registered desktop tools and attached screenshots "
    "(zero Accessibility tree). Coordinates are in the attached image pixel space with "
    "origin (0, 0) at top-left. Scroll delta_y is negative to scroll down and positive to "
    "scroll up. Batch related clicks and keystrokes into a single desktop_act actions array "
    "whenever safe, use desktop_inspect for small text, and adapt immediately whenever a "
    "live voice guidance message arrives mid-task. When you set `reason` on desktop_act at a "
    "major milestone, write one brief natural human phrase under ten words (never action counts, "
    "tool names, or coordinates)."
)


@dataclass(frozen=True, slots=True)
class _DesktopRunRequest:
    goal: str
    helper: Path
    cfg: ResolvedConfig
    approved_owners: frozenset[str]
    allow_full_display: bool
    use_jarvis: bool
    use_listening: bool
    max_turns: int


def _resolve_piper_config(voice_cfg: object | None) -> PiperSpeechConfig:
    env_cfg = PiperSpeechConfig.from_env()
    if voice_cfg is None:
        return env_cfg
    binary = getattr(voice_cfg, "piper_bin", None) or env_cfg.binary_path
    model = getattr(voice_cfg, "piper_model", None) or env_cfg.model_path
    cfg_path = getattr(voice_cfg, "piper_config", None) or env_cfg.config_path
    raw_scale = getattr(voice_cfg, "piper_length_scale", None)
    length_scale = float(raw_scale) if isinstance(raw_scale, int | float) else env_cfg.length_scale
    return PiperSpeechConfig(
        binary_path=str(binary),
        model_path=str(model),
        config_path=str(cfg_path) if cfg_path else None,
        length_scale=length_scale,
    )


def _build_helper_command(helper: Path, scratch_dir: Path, cfg: ResolvedConfig) -> list[str]:
    cmd = [str(helper), "--pipe", "--desktop", "--scratch-dir", str(scratch_dir)]
    if cfg.desktop.show_overlay:
        cmd.append("--overlay")
    if cfg.desktop.show_orb:
        cmd.append("--orb")
    return cmd


def _milestone_from_tool_call(tool_input: object) -> tuple[str, bool]:
    if not isinstance(tool_input, dict):
        return "", False
    action = tool_input.get("action")
    if action == "launch_app":
        app_name = str(tool_input.get("app") or "the app").strip()
        return f"Opening {app_name}.", False
    reason = tool_input.get("reason")
    if isinstance(reason, str) and is_natural_narration(reason):
        return " ".join(reason.split()).strip()[:110], False
    return "", False


def _build_steering_coordinator(
    req: _DesktopRunRequest,
    session: DesktopVisionSession,
) -> tuple[PiperSpeechSynthesizer | None, JarvisSteeringCoordinator]:
    synth: PiperSpeechSynthesizer | None = None
    companion: JarvisVoiceCompanion | None = None
    listener: AppleSpeechListener | None = None

    def _overlay(state: AppleOrbState, caption: str) -> None:
        set_desktop_overlay_state(session, state=state, caption=caption)

    if req.use_listening:
        wake = getattr(req.cfg.voice, "apple_wake_word", None) or "jarvis"
        locale = getattr(req.cfg.voice, "apple_locale", None) or "en_US"
        try:
            listener = AppleSpeechListener(
                AppleSpeechConfig(
                    helper_path=str(req.helper),
                    wake_word=str(wake),
                    wake_enabled=True,
                    steering=True,
                    locale=str(locale),
                    show_orb=False,
                )
            )
        except AppleSpeechError:
            listener = None

    coord_holder: list[JarvisSteeringCoordinator] = []

    def _on_voice_state(state: AppleOrbState, caption: str) -> None:
        if coord_holder:
            coord_holder[0].handle_companion_state(state, caption)
        else:
            _overlay(state, caption)

    if req.use_jarvis:
        synth = PiperSpeechSynthesizer(_resolve_piper_config(req.cfg.voice))
        if synth.is_configured():
            companion = JarvisVoiceCompanion(
                synth,
                on_state_change=_on_voice_state,
                idle_state="acting",
            )

    coordinator = JarvisSteeringCoordinator(
        companion=companion,
        listener=listener,
        on_overlay_state=_overlay,
    )
    coord_holder.append(coordinator)
    return synth, coordinator


def _execute_desktop_goal(
    req: _DesktopRunRequest,
    session: DesktopVisionSession,
    client: BaseLLMClient,
    coordinator: JarvisSteeringCoordinator,
    sink: InMemoryReceiptSink,
) -> None:
    registry = ToolRegistry()
    register_desktop_tools(
        registry,
        session=session,
        gate=PermissionGate(get_permissions_file()),
        inline_images=req.cfg.desktop.inline_images,
    )
    memory = MemoryManager()
    memory.add_message(Message(role="user", content=req.goal))
    turns = 0
    failures = 0

    def _inject_steering() -> None:
        directive = coordinator.poll_steering()
        if directive:
            memory.add_message(Message(role="user", content=directive))

    def _on_event(ev: str, data: dict[str, Any]) -> None:
        nonlocal turns, failures
        _inject_steering()
        if ev == "thinking":
            turns += 1
            if hasattr(client, "configure_reasoning"):
                client.configure_reasoning(
                    effort=recommend_reasoning_effort(consecutive_failures=failures)
                )
            set_desktop_overlay_state(session, state="thinking", caption=f"Turn {turns}")
        elif ev == "tool_call":
            note, priority = _milestone_from_tool_call(data.get("input"))
            if note:
                coordinator.narrate_milestone(note, priority=priority)
            set_desktop_overlay_state(session, state="acting", caption=str(data.get("name", "")))
        elif ev == "tool_result":
            failures = failures + 1 if '"ok":false' in str(data.get("result", "")) else 0

    coordinator.narrate_milestone(
        "Jarvis online alongside Hachi. Starting on your screen now.",
        caption="Jarvis online",
        priority=True,
    )
    loop = ExecutionLoop(
        llm_client=client,
        registry=registry,
        memory=memory,
        base_system_prompt=_DESKTOP_SYSTEM_PROMPT,
        on_event=_on_event,
        cost_tracker=CostTracker(),
    )
    started = time.perf_counter()
    effective_max_turns = req.max_turns if req.max_turns > 0 else 10_000
    reply = loop.run(max_iterations=effective_max_turns)
    elapsed = time.perf_counter() - started
    spoken_summary = summarize_spoken_reply(reply)
    coordinator.narrate_milestone(spoken_summary, caption=spoken_summary[:72], priority=True)
    set_desktop_overlay_state(session, state="idle", caption="Done")
    loop.shutdown()
    failed = sum(1 for r in sink.receipts if r.effect_status != "succeeded")
    console.print(
        Panel(
            f"{reply}\n\n[dim]Turns: {turns} | Receipts: {len(sink.receipts)} "
            f"(failed={failed}) | Steered: {coordinator.steering_count} | "
            f"Elapsed: {elapsed:.2f} s[/dim]",
            title="Jarvis + Hachi Desktop Result",
        )
    )


def _run_desktop_session(
    req: _DesktopRunRequest,
    *,
    existing_listener: AppleSpeechListener | None = None,
) -> None:
    store = create_default_secret_store(paths=get_hachi_paths())
    client = create_llm_client(
        req.cfg.provider.model_dump(),
        secret_store=store,
        max_tokens=req.cfg.agent.max_tokens,
    )
    if hasattr(client, "configure_reasoning"):
        client.configure_reasoning(effort="low")
    sink = InMemoryReceiptSink()
    with tempfile.TemporaryDirectory(prefix="hachi-desktop-") as tmp_dir:
        cmd = _build_helper_command(req.helper, Path(tmp_dir), req.cfg)
        session = DesktopVisionSession(
            DesktopVisionPipeTransport(cmd, timeout=25.0),
            config=DesktopSessionConfig(
                scope=DesktopApprovalScope(
                    approved_owners=req.approved_owners,
                    allow_full_display=req.allow_full_display,
                    require_confirm_for_risky=req.cfg.desktop.require_confirm_for_risky,
                    max_actions=req.cfg.desktop.max_actions,
                ),
                session_id="cli-desktop",
            ),
            receipt_sink=sink,
        )
        synth: PiperSpeechSynthesizer | None = None
        coordinator: JarvisSteeringCoordinator
        if existing_listener is not None:
            synth, coordinator = _build_turn_coordinator_with_listener(
                req, session, existing_listener
            )
        else:
            synth, coordinator = _build_steering_coordinator(req, session)
        try:
            _execute_desktop_goal(req, session, client, coordinator, sink)
        finally:
            coordinator.close(drain=True, keep_listener=existing_listener is not None)
            if existing_listener is not None:
                existing_listener.set_state("idle", caption="")
            if synth is not None:
                synth.close()
            session.close()
            if hasattr(client, "close"):
                client.close()


def _build_turn_coordinator_with_listener(
    req: _DesktopRunRequest,
    session: DesktopVisionSession,
    listener: AppleSpeechListener,
) -> tuple[PiperSpeechSynthesizer | None, JarvisSteeringCoordinator]:
    synth: PiperSpeechSynthesizer | None = None
    companion: JarvisVoiceCompanion | None = None

    def _overlay(state: AppleOrbState, caption: str) -> None:
        set_desktop_overlay_state(session, state=state, caption=caption)

    coord_holder: list[JarvisSteeringCoordinator] = []

    def _on_voice_state(state: AppleOrbState, caption: str) -> None:
        if coord_holder:
            coord_holder[0].handle_companion_state(state, caption)
        else:
            _overlay(state, caption)

    if req.use_jarvis:
        synth = PiperSpeechSynthesizer(_resolve_piper_config(req.cfg.voice))
        if synth.is_configured():
            companion = JarvisVoiceCompanion(
                synth,
                on_state_change=_on_voice_state,
                idle_state="acting",
            )

    coordinator = JarvisSteeringCoordinator(
        companion=companion,
        listener=listener,
        on_overlay_state=_overlay,
    )
    coord_holder.append(coordinator)
    return synth, coordinator


def _validate_desktop_prerequisites(
    goal: str,
    app_names: Sequence[str],
    *,
    full_display: bool | None,
    jarvis_mode: tuple[bool | None, bool],
    max_turns: int,
) -> _DesktopRunRequest:
    if sys.platform != "darwin":
        console.print(
            "[bold red]Error:[/] `hachi desktop run` requires macOS 26+ on Apple silicon."
        )
        raise typer.Exit(2)
    cfg = load_effective_config()
    if cfg.permissions.tier == "sandbox":
        console.print("[bold red]Error:[/] Desktop tools are disabled in the 'sandbox' tier.")
        raise typer.Exit(2)
    helper = resolve_desktop_helper_path(cfg.desktop.helper_path)
    if helper is None:
        console.print(
            "[bold red]Error:[/] Jarvis optional macOS companion bundle is not installed. "
            "Run `hachi desktop install --with-voice` (see ADR-0013)."
        )
        raise typer.Exit(2)
    jarvis_flag, listen_flag = jarvis_mode
    use_jarvis = (
        bool(getattr(cfg.voice, "jarvis_inline_narration", False))
        if jarvis_flag is None
        else jarvis_flag
    )
    return _DesktopRunRequest(
        goal=goal,
        helper=helper,
        cfg=cfg,
        approved_owners=frozenset([*cfg.desktop.approved_owners, *app_names]),
        allow_full_display=(
            cfg.desktop.allow_full_display if full_display is None else full_display
        ),
        use_jarvis=use_jarvis,
        use_listening=listen_flag,
        max_turns=max_turns,
    )


@desktop_app.command("status")
def desktop_status(
    json_output: bool = typer.Option(False, "--json", help="Print machine-readable JSON."),
) -> None:
    """Check Jarvis optional macOS package, TCC Screen Recording, and voice readiness."""
    cfg = load_effective_config()
    check = probe_desktop_environment(
        helper_path=cfg.desktop.helper_path,
        piper_config=_resolve_piper_config(cfg.voice),
    )
    manifest = read_jarvis_bundle_manifest()
    payload: dict[str, object] = {
        "enabled": cfg.desktop.enabled,
        "permissions_tier": cfg.permissions.tier,
        "allow_full_display": cfg.desktop.allow_full_display,
        "approved_owners": list(cfg.desktop.approved_owners),
        "require_confirm_for_risky": cfg.desktop.require_confirm_for_risky,
        "jarvis_bundle_installed": manifest is not None,
        "jarvis_bundle_version": manifest.version if manifest is not None else None,
        "jarvis_voice_model": manifest.voice_model_name if manifest is not None else None,
        **check.to_dict(),
    }
    if json_output:
        print(json.dumps(payload, indent=2))
        return
    console.print(Panel(json.dumps(payload, indent=2), title="Jarvis + Hachi Desktop Status"))


@desktop_app.command("install")
def desktop_install(
    with_voice: bool = typer.Option(
        False,
        "--with-voice",
        help="Also download Jarvis's local Piper voice model (jgkawell/jarvis).",
    ),
    voice_quality: Literal["medium", "high"] = typer.Option(
        "medium",
        "--voice-quality",
        help="Voice model quality: 'medium' (37 ms warm, jarvis-rs default) or 'high'.",
    ),
) -> None:
    """Install Hachi's optional macOS Jarvis Computer Use companion package."""
    try:
        manifest = install_jarvis_bundle(
            JarvisInstallOptions(with_voice=with_voice, voice_quality=voice_quality)
        )
    except JarvisBundleError as exc:
        console.print(f"[bold red]Install failed ({exc.code}):[/] {exc.detail}")
        raise typer.Exit(1) from exc
    console.print(
        Panel(
            f"Installed optional package [bold]{manifest.package_name}[/bold] "
            f"v{manifest.version} ({manifest.arch})\n"
            f"Helper: {manifest.helper_path}\n"
            f"Voice:  {manifest.voice_model_path or 'not downloaded (pass --with-voice)'}",
            title="Jarvis Companion Installed",
        )
    )


@desktop_app.command("uninstall")
def desktop_uninstall(
    remove_voice: bool = typer.Option(
        False,
        "--remove-voice",
        help="Also delete downloaded local Jarvis Piper voice models.",
    ),
) -> None:
    """Remove Hachi's optional macOS Jarvis Computer Use companion package."""
    removed = uninstall_jarvis_bundle(remove_voice=remove_voice)
    if removed:
        console.print("Removed the optional macOS Jarvis Computer Use companion bundle.")
    else:
        console.print("Optional Jarvis bundle was not installed.")


@desktop_app.command("run")
def desktop_run(
    goal: str = typer.Argument(..., help="Natural-language desktop goal for Hachi to execute."),
    app: list[str] = typer.Option(  # noqa: B008
        [],
        "--app",
        help="Approved macOS app owner name (repeatable; merges with [desktop].approved_owners).",
    ),
    full_display: bool | None = typer.Option(
        None,
        "--full-display/--window-only",
        help="Allow full-display capture including Menu Bar and Dock.",
    ),
    jarvis: Literal["auto", "off", "narrate", "steer"] = typer.Option(
        "auto",
        "--jarvis",
        help=(
            "Jarvis voice mode: 'auto' (config), 'off', 'narrate' (occasional Piper speech), "
            "or 'steer' (Piper narration + live 'Jarvis, ...' wake-word steering)."
        ),
    ),
    max_turns: int = typer.Option(
        0,
        "--max-turns",
        min=0,
        help="Optional maximum loop turns (0 = unlimited).",
    ),
) -> None:
    """Run one opt-in pure-vision macOS desktop automation goal with Jarvis."""
    jarvis_flag: bool | None = None if jarvis == "auto" else (jarvis != "off")
    listen_flag = jarvis == "steer"
    req = _validate_desktop_prerequisites(
        goal,
        app,
        full_display=full_display,
        jarvis_mode=(jarvis_flag, listen_flag),
        max_turns=max_turns,
    )
    try:
        _run_desktop_session(req)
    except DesktopVisionError as exc:
        console.print(f"[bold red]Desktop error ({exc.code}):[/] {exc.detail}")
        raise typer.Exit(1) from exc


@desktop_app.command("listen")
def desktop_listen(
    app: list[str] = typer.Option(  # noqa: B008
        [],
        "--app",
        help="Approved macOS app owner name (repeatable; merges with [desktop].approved_owners).",
    ),
    full_display: bool | None = typer.Option(
        None,
        "--full-display/--window-only",
        help="Allow full-display capture including Menu Bar and Dock.",
    ),
    max_turns: int = typer.Option(
        0,
        "--max-turns",
        min=0,
        help="Optional maximum loop turns per dictated goal (0 = unlimited).",
    ),
) -> None:
    """Stand by for Right-Option Push-to-Command dictation with live 'Jarvis' turn steering."""
    base_req = _validate_desktop_prerequisites(
        "",
        app,
        full_display=full_display,
        jarvis_mode=(True, True),
        max_turns=max_turns,
    )
    wake = getattr(base_req.cfg.voice, "apple_wake_word", None) or "jarvis"
    locale = getattr(base_req.cfg.voice, "apple_locale", None) or "en_US"
    try:
        listener = AppleSpeechListener(
            AppleSpeechConfig(
                helper_path=str(base_req.helper),
                wake_word=str(wake),
                wake_enabled=True,
                steering=True,
                push_to_command=True,
                locale=str(locale),
                show_orb=True,
            )
        )
    except AppleSpeechError as exc:
        console.print(f"[bold red]Speech error ({exc.code}):[/] {exc.detail}")
        raise typer.Exit(1) from exc

    standby = JarvisSteeringCoordinator(listener=listener)
    console.print(
        Panel(
            "Hold [bold]Right Option (⌥)[/bold] to summon the Jarvis orb and dictate a goal.\n"
            "Release Right Option to execute. During a turn, say [bold]Jarvis, ...[/bold] "
            "to steer live. Press Ctrl+C to exit.",
            title="Jarvis Push-to-Command Standby",
        )
    )
    try:
        while True:
            goal = standby.await_push_to_command_goal(poll_timeout=0.25)
            if not goal:
                continue
            console.print(f"[bold cyan]Dictated goal:[/] {goal}")
            turn_req = _DesktopRunRequest(
                goal=goal,
                helper=base_req.helper,
                cfg=base_req.cfg,
                approved_owners=base_req.approved_owners,
                allow_full_display=base_req.allow_full_display,
                use_jarvis=True,
                use_listening=True,
                max_turns=max_turns,
            )
            try:
                _run_desktop_session(turn_req, existing_listener=listener)
            except DesktopVisionError as exc:
                console.print(f"[bold red]Desktop error ({exc.code}):[/] {exc.detail}")
            listener.set_state("idle", caption="")
    except KeyboardInterrupt:
        console.print("\nJarvis Push-to-Command stopped.")
    finally:
        listener.close()
