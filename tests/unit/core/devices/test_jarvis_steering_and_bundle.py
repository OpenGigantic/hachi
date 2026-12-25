"""Unit tests for Jarvis optional macOS companion bundle and live steering."""

from __future__ import annotations

import json
from pathlib import Path
from typing import TYPE_CHECKING, cast

import pytest
from typer.testing import CliRunner

from hachi.cli.commands.desktop import _milestone_from_tool_call
from hachi.cli.main import app
from hachi.core.devices import (
    AppleSpeechConfig,
    AppleSpeechEvent,
    AppleSpeechListener,
    JarvisBundleError,
    JarvisInstallOptions,
    JarvisNarrationPolicy,
    JarvisSteeringCoordinator,
    JarvisVoiceCompanion,
    PiperSpeechConfig,
    PiperSpeechSynthesizer,
    default_jarvis_voice_path,
    install_jarvis_bundle,
    is_natural_narration,
    read_jarvis_bundle_manifest,
    summarize_spoken_reply,
    uninstall_jarvis_bundle,
)

if TYPE_CHECKING:
    from collections.abc import Sequence


class _RecordingListener:
    def __init__(self, events: list[AppleSpeechEvent]) -> None:
        self._events = list(events)
        self.states: list[tuple[str, str]] = []
        self.closed = False

    def read_event(self, *, timeout: float = 0.25) -> AppleSpeechEvent | None:
        del timeout
        return self._events.pop(0) if self._events else None

    def set_state(self, state: str, *, caption: str = "") -> None:
        self.states.append((state, caption))

    def close(self) -> None:
        self.closed = True


class TestJarvisSteeringCoordinator:
    def test_throttles_routine_narration_and_honors_priority_milestones(self) -> None:
        now = [10.0]
        spoken: list[bytes] = []
        synth = PiperSpeechSynthesizer(
            PiperSpeechConfig(binary_path="/bin/true", model_path="/tmp/fake.onnx"),
            synthesizer=lambda t: t.encode("utf-8"),
        )
        with JarvisVoiceCompanion(synth, player=lambda p: spoken.append(p.read_bytes())) as comp:
            coord = JarvisSteeringCoordinator(
                companion=comp,
                policy=JarvisNarrationPolicy(min_interval_seconds=5.0),
                clock=lambda: now[0],
            )
            assert coord.narrate_milestone("First status") is True
            now[0] = 12.0
            assert coord.narrate_milestone("Too soon routine status") is False
            assert coord.narrate_milestone("Opening Calculator", priority=True) is True
            now[0] = 18.0
            assert coord.narrate_milestone("After cooldown") is True
            assert comp.wait_until_quiet(timeout=5.0)
            coord.close(drain=True)

        assert spoken == [b"First status", b"Opening Calculator", b"After cooldown"]

    def test_poll_steering_handles_wake_partial_final_and_acknowledges(self) -> None:
        overlay_events: list[tuple[str, str]] = []
        spoken: list[bytes] = []
        listener = _RecordingListener(
            [
                AppleSpeechEvent(v=1, event="wake", text="skip"),
                AppleSpeechEvent(v=1, event="partial", text="skip the ads"),
                AppleSpeechEvent(v=1, event="final", text="skip the ads and open paper two"),
            ]
        )
        synth = PiperSpeechSynthesizer(
            PiperSpeechConfig(binary_path="/bin/true", model_path="/tmp/fake.onnx"),
            synthesizer=lambda t: t.encode("utf-8"),
        )
        with JarvisVoiceCompanion(synth, player=lambda p: spoken.append(p.read_bytes())) as comp:
            coord = JarvisSteeringCoordinator(
                companion=comp,
                listener=cast("AppleSpeechListener", listener),
                on_overlay_state=lambda st, cap: overlay_events.append((st, cap)),
            )
            coord.handle_companion_state("speaking", "Narrating")
            directive = coord.poll_steering()
            assert "skip the ads and open paper two" in directive
            assert coord.steering_count == 1
            assert comp.wait_until_quiet(timeout=5.0)
            coord.close(drain=True)

        assert ("speaking", "Narrating") in listener.states
        assert ("heard", "skip") in overlay_events
        assert ("heard", "skip the ads") in overlay_events
        assert listener.closed is True
        assert any(b"Adjusting course" in item for item in spoken)

    def test_filters_mechanical_gibberish_and_deduplicates_milestones(self) -> None:
        now = [10.0]
        spoken: list[bytes] = []
        synth = PiperSpeechSynthesizer(
            PiperSpeechConfig(binary_path="/bin/true", model_path="/tmp/fake.onnx"),
            synthesizer=lambda t: t.encode("utf-8"),
        )
        with JarvisVoiceCompanion(synth, player=lambda p: spoken.append(p.read_bytes())) as comp:
            coord = JarvisSteeringCoordinator(
                companion=comp,
                policy=JarvisNarrationPolicy(min_interval_seconds=2.0),
                clock=lambda: now[0],
            )
            assert is_natural_narration("Opening YouTube now.") is True
            assert is_natural_narration("Executing 4 tasks on screen.") is False
            assert is_natural_narration("Running 3 actions.") is False
            assert is_natural_narration("desktop_act click (400, 68)") is False
            assert is_natural_narration("Switching windows.") is False

            assert coord.narrate_milestone("Executing 4 tasks.") is False
            assert coord.narrate_milestone("Running 3 actions.") is False
            assert coord.narrate_milestone("Opening YouTube.") is True
            now[0] = 20.0
            assert coord.narrate_milestone("Opening YouTube.") is False
            assert coord.narrate_milestone("Downloading Blender for Mac.") is True
            assert comp.wait_until_quiet(timeout=5.0)
            coord.close(drain=True)

        assert spoken == [b"Opening YouTube.", b"Downloading Blender for Mac."]
        assert _milestone_from_tool_call({"actions": [{}, {}, {}, {}]}) == ("", False)
        assert _milestone_from_tool_call({"action": "switch_window"}) == ("", False)
        assert _milestone_from_tool_call({"action": "launch_app", "app": "Blender"}) == (
            "Opening Blender.",
            False,
        )

    def test_push_to_command_goal_and_keep_listener_across_turns(self) -> None:
        overlay_events: list[tuple[str, str]] = []
        listener = _RecordingListener(
            [
                AppleSpeechEvent(v=1, event="wake", text=""),
                AppleSpeechEvent(v=1, event="partial", text="open YouTube"),
                AppleSpeechEvent(v=1, event="final", text="open YouTube and play music"),
            ]
        )
        cfg = AppleSpeechConfig(
            helper_path="/tmp/helper",
            wake_word="jarvis",
            steering=True,
            push_to_command=True,
        )
        assert cfg.push_to_command is True

        coord = JarvisSteeringCoordinator(
            listener=cast("AppleSpeechListener", listener),
            on_overlay_state=lambda st, cap: overlay_events.append((st, cap)),
        )
        assert coord.await_push_to_command_goal() is None
        assert coord.await_push_to_command_goal() is None
        assert coord.await_push_to_command_goal() == "open YouTube and play music"
        listener._events.append(AppleSpeechEvent(v=1, event="final", text="stale echo"))
        coord.close(keep_listener=True)
        assert listener.closed is False
        assert listener._events == []
        assert ("heard", "Listening...") in overlay_events
        assert ("heard", "open YouTube") in overlay_events
        assert ("thinking", "open YouTube and play music") in overlay_events

    def test_summarize_spoken_reply_strips_markdown_and_keeps_answer(self) -> None:
        reply = (
            "You have **14,342.67 credits left** on Sarvam API (indus.sarvam.ai), "
            "shown on the Billing page. Your account is on the pay-as-you-go plan.\n\n"
            "- Extra bullet that should not be read aloud"
        )
        spoken = summarize_spoken_reply(reply)
        assert "**" not in spoken
        assert "indus.sarvam.ai" not in spoken
        assert "14,342.67 credits left" in spoken
        assert "Extra bullet" not in spoken
        assert summarize_spoken_reply("") == "Task complete, sir."
        assert summarize_spoken_reply("What should I look for?") == "What should I look for?"
        assert summarize_spoken_reply("[INCOMPLETE] Reached 35 iterations.") == (
            "I ran out of steps, sir. Hold Right Option if you want me to continue."
        )


class TestJarvisOptionalBundle:
    def test_install_manifest_voice_discovery_and_uninstall(self, tmp_path: Path) -> None:
        src_dir = tmp_path / "swift_src"
        src_dir.mkdir()
        for name in (
            "CanvasFixture.swift",
            "VisionCapture.swift",
            "VisionInput.swift",
            "VisionOverlay.swift",
            "VisionSpeech.swift",
            "VisionSession.swift",
            "VisionPeer.swift",
        ):
            (src_dir / name).write_text("// stub\n", encoding="utf-8")

        def _fake_build(argv: Sequence[str], timeout: float) -> tuple[int, bytes, bytes]:
            del timeout
            out_idx = list(argv).index("-o") + 1
            Path(argv[out_idx]).write_bytes(b"fake-macho-helper")
            return 0, b"", b""

        def _fake_download(url: str, dest: Path) -> None:
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_bytes(f"asset:{url}".encode())

        data_dir = tmp_path / "hachi-data"
        manifest = install_jarvis_bundle(
            JarvisInstallOptions(
                with_voice=True,
                voice_quality="medium",
                data_dir=data_dir,
                source_dir=src_dir,
                platform_name="darwin",
            ),
            runner=_fake_build,
            downloader=_fake_download,
        )
        assert manifest.package_name == "hachi-jarvis-macos"
        assert Path(manifest.helper_path).is_file()
        assert manifest.voice_model_name == "en_GB-jarvis-medium.onnx"
        assert manifest.voice_model_path is not None
        assert Path(manifest.voice_model_path).is_file()

        loaded = read_jarvis_bundle_manifest(data_dir=data_dir)
        assert loaded == manifest
        assert default_jarvis_voice_path(data_dir=data_dir) == Path(manifest.voice_model_path)

        assert uninstall_jarvis_bundle(remove_voice=True, data_dir=data_dir) is True
        assert read_jarvis_bundle_manifest(data_dir=data_dir) is None
        assert default_jarvis_voice_path(data_dir=data_dir) is None

    def test_install_rejects_non_macos_platform(self, tmp_path: Path) -> None:
        with pytest.raises(JarvisBundleError) as exc_info:
            install_jarvis_bundle(JarvisInstallOptions(data_dir=tmp_path, platform_name="linux"))
        assert exc_info.value.code == "desktop.unsupported_platform"

    def test_cli_desktop_status_reports_optional_bundle_fields(self) -> None:
        runner = CliRunner()
        res = runner.invoke(app, ["desktop", "status", "--json"])
        assert res.exit_code == 0
        payload = json.loads(res.stdout)
        assert "jarvis_bundle_installed" in payload
        assert "jarvis_bundle_version" in payload
        assert "jarvis_voice_model" in payload

    def test_cli_desktop_listen_help_exposes_right_option_ptt(self) -> None:
        runner = CliRunner()
        res = runner.invoke(app, ["desktop", "listen", "--help"])
        assert res.exit_code == 0
        assert "Right-Option Push-to-Command" in res.stdout

    def test_full_display_scope_with_empty_allowlist_approves_all_windows(self) -> None:
        from hachi.core.devices import DesktopApprovalScope

        unrestricted = DesktopApprovalScope(allow_full_display=True)
        assert unrestricted.is_window_approved(owner="Codex", window_id=42) is True

        scoped = DesktopApprovalScope(
            approved_owners=frozenset({"Safari"}),
            allow_full_display=True,
        )
        assert scoped.is_window_approved(owner="Codex", window_id=42) is False
        assert scoped.is_window_approved(owner="Safari", window_id=42) is True

        window_only = DesktopApprovalScope(allow_full_display=False)
        assert window_only.is_window_approved(owner="Codex", window_id=42) is False
