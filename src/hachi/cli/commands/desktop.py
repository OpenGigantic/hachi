"""Opt-in macOS pure-vision desktop automation CLI (`hachi desktop`)."""

from __future__ import annotations

import json
import sys
import tempfile
import time
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any

import typer
from rich.console import Console
from rich.panel import Panel

from hachi.core.agent import ExecutionLoop, ToolRegistry
from hachi.core.config import ResolvedConfig, get_hachi_paths, load_effective_config
from hachi.core.devices import (
    DesktopApprovalScope,
    DesktopSessionConfig,
    DesktopVisionError,
    DesktopVisionPipeTransport,
    DesktopVisionSession,
    InMemoryReceiptSink,
    JarvisVoiceCompanion,
    PiperSpeechConfig,
    PiperSpeechSynthesizer,
    probe_desktop_environment,
    recommend_reasoning_effort,
    resolve_desktop_helper_path,
    set_desktop_overlay_state,
)
from hachi.core.llm import BaseLLMClient, CostTracker, Message, create_llm_client
from hachi.core.memory import MemoryManager
from hachi.core.security import PermissionGate, create_default_secret_store
from hachi.gateway.workspace import get_permissions_file
from hachi.tools.desktop_tools import register_desktop_tools

if TYPE_CHECKING:
    from collections.abc import Sequence

desktop_app = typer.Typer(
    help="Opt-in native macOS pure-vision desktop automation and Jarvis companion.",
    no_args_is_help=True,
)
console = Console()

_DESKTOP_SYSTEM_PROMPT = (
    "You are Hachi operating a real macOS desktop using only the registered desktop tools "
    "and attached screenshots (zero Accessibility tree). Coordinates are in the attached "
    "image pixel space with origin (0, 0) at top-left. Scroll delta_y is negative to scroll "
    "down and positive to scroll up. Batch related clicks and keystrokes into a single "
    "desktop_act actions array whenever safe, and use desktop_inspect for small text."
)


@dataclass(frozen=True, slots=True)
class _DesktopRunRequest:
    goal: str
    helper: Path
    cfg: ResolvedConfig
    approved_owners: frozenset[str]
    allow_full_display: bool
    use_jarvis: bool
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


def _narration_from_tool_call(tool_input: object) -> str:
    if not isinstance(tool_input, dict):
        return ""
    actions = tool_input.get("actions")
    if isinstance(actions, list) and actions:
        return f"Running {len(actions)} desktop actions."
    action = tool_input.get("action")
    if action == "launch_app":
        return f"Opening {tool_input.get('app', 'the app')}."
    if action == "switch_window":
        return "Switching windows."
    reason = tool_input.get("reason")
    return str(reason)[:120] if isinstance(reason, str) and reason.strip() else ""


def _build_optional_companion(
    req: _DesktopRunRequest,
    session: DesktopVisionSession,
) -> tuple[PiperSpeechSynthesizer | None, JarvisVoiceCompanion | None]:
    if not req.use_jarvis:
        return None, None
    synth = PiperSpeechSynthesizer(_resolve_piper_config(req.cfg.voice))
    if not synth.is_configured():
        return synth, None
    companion = JarvisVoiceCompanion(
        synth,
        on_state_change=lambda st, cap: set_desktop_overlay_state(session, state=st, caption=cap),
        idle_state="acting",
    )
    return synth, companion


def _execute_desktop_goal(
    req: _DesktopRunRequest,
    session: DesktopVisionSession,
    client: BaseLLMClient,
    companion: JarvisVoiceCompanion | None,
    sink: InMemoryReceiptSink,
) -> None:
    registry = ToolRegistry()
    register_desktop_tools(
        registry,
        session=session,
        gate=PermissionGate(get_permissions_file()),
        inline_images=req.cfg.desktop.inline_images,
    )
    turns = 0
    failures = 0

    def _on_event(ev: str, data: dict[str, Any]) -> None:
        nonlocal turns, failures
        if ev == "thinking":
            turns += 1
            if hasattr(client, "configure_reasoning"):
                client.configure_reasoning(
                    effort=recommend_reasoning_effort(consecutive_failures=failures)
                )
            set_desktop_overlay_state(session, state="thinking", caption=f"Turn {turns}")
        elif ev == "tool_call":
            note = _narration_from_tool_call(data.get("input"))
            if companion is not None and note:
                companion.speak_inline(note, caption=note[:72])
            set_desktop_overlay_state(session, state="acting", caption=str(data.get("name", "")))
        elif ev == "tool_result":
            failures = failures + 1 if '"ok":false' in str(data.get("result", "")) else 0

    memory = MemoryManager()
    memory.add_message(Message(role="user", content=req.goal))
    loop = ExecutionLoop(
        llm_client=client,
        registry=registry,
        memory=memory,
        base_system_prompt=_DESKTOP_SYSTEM_PROMPT,
        on_event=_on_event,
        cost_tracker=CostTracker(),
    )
    started = time.perf_counter()
    reply = loop.run(max_iterations=req.max_turns)
    elapsed = time.perf_counter() - started
    set_desktop_overlay_state(session, state="idle", caption="Done")
    loop.shutdown()
    failed = sum(1 for r in sink.receipts if r.effect_status != "succeeded")
    console.print(
        Panel(
            f"{reply}\n\n[dim]Turns: {turns} | Receipts: {len(sink.receipts)} "
            f"(failed={failed}) | Elapsed: {elapsed:.2f} s[/dim]",
            title="Hachi Desktop Result",
        )
    )


def _run_desktop_session(req: _DesktopRunRequest) -> None:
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
        synth, companion = _build_optional_companion(req, session)
        try:
            _execute_desktop_goal(req, session, client, companion, sink)
        finally:
            if companion is not None:
                companion.close(drain=True)
            if synth is not None:
                synth.close()
            session.close()
            if hasattr(client, "close"):
                client.close()


def _validate_desktop_prerequisites(
    app_names: Sequence[str],
    *,
    full_display: bool | None,
    jarvis: bool | None,
    max_turns: int,
    goal: str,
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
            "[bold red]Error:[/] Native desktop vision helper not found. "
            "Set [desktop].helper_path or HACHI_DESKTOP_HELPER (see ADR-0013)."
        )
        raise typer.Exit(2)
    use_jarvis = (
        bool(getattr(cfg.voice, "jarvis_inline_narration", False)) if jarvis is None else jarvis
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
        max_turns=max_turns,
    )


@desktop_app.command("status")
def desktop_status(
    json_output: bool = typer.Option(False, "--json", help="Print machine-readable JSON."),
) -> None:
    """Check macOS desktop vision helper, TCC Screen Recording, and local voice readiness."""
    cfg = load_effective_config()
    check = probe_desktop_environment(
        helper_path=cfg.desktop.helper_path,
        piper_config=_resolve_piper_config(cfg.voice),
    )
    payload: dict[str, object] = {
        "enabled": cfg.desktop.enabled,
        "permissions_tier": cfg.permissions.tier,
        "allow_full_display": cfg.desktop.allow_full_display,
        "approved_owners": list(cfg.desktop.approved_owners),
        "require_confirm_for_risky": cfg.desktop.require_confirm_for_risky,
        **check.to_dict(),
    }
    if json_output:
        print(json.dumps(payload, indent=2))
        return
    console.print(Panel(json.dumps(payload, indent=2), title="Hachi Desktop Status"))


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
    jarvis: bool | None = typer.Option(
        None, "--jarvis/--no-jarvis", help="Speak inline status updates with local Piper TTS."
    ),
    max_turns: int = typer.Option(14, "--max-turns", min=1, max=40, help="Maximum loop turns."),
) -> None:
    """Run one opt-in pure-vision macOS desktop automation goal through ExecutionLoop."""
    req = _validate_desktop_prerequisites(
        app,
        full_display=full_display,
        jarvis=jarvis,
        max_turns=max_turns,
        goal=goal,
    )
    try:
        _run_desktop_session(req)
    except DesktopVisionError as exc:
        console.print(f"[bold red]Desktop error ({exc.code}):[/] {exc.detail}")
        raise typer.Exit(1) from exc
