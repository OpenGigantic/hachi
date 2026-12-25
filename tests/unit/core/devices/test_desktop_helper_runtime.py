"""Unit tests for ADR-0013 helper locator, TCC diagnostics, speech wiring, and CLI."""

from __future__ import annotations

import json
from pathlib import Path
from typing import TYPE_CHECKING

from typer.testing import CliRunner

from hachi.cli.main import app
from hachi.core.config import DesktopSettings, ResolvedConfig, VoiceSettings
from hachi.core.devices import (
    PiperSpeechConfig,
    probe_desktop_environment,
    resolve_desktop_helper_path,
)
from hachi.core.providers import (
    AppleSpeechProvider,
    PiperSpeechProvider,
    build_configured_stt_provider,
    build_configured_tts_provider,
)

if TYPE_CHECKING:
    from collections.abc import Sequence

    import pytest


class TestDesktopHelperRuntime:
    def test_resolve_helper_prefers_configured_then_env(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        cfg_bin = tmp_path / "configured-helper"
        cfg_bin.write_bytes(b"bin")
        env_bin = tmp_path / "env-helper"
        env_bin.write_bytes(b"bin")
        monkeypatch.setenv("HACHI_DESKTOP_HELPER", str(env_bin))

        assert resolve_desktop_helper_path(str(cfg_bin)) == cfg_bin.resolve()
        assert resolve_desktop_helper_path(None) == env_bin.resolve()

    def test_probe_reports_unsupported_platform(self, tmp_path: Path) -> None:
        check = probe_desktop_environment(
            helper_path=str(tmp_path / "missing"),
            piper_config=PiperSpeechConfig(binary_path="", model_path=""),
            platform="linux",
        )
        assert check.platform_supported is False
        assert check.helper_found is False
        assert check.screen_recording is None

    def test_probe_parses_granted_and_denied_screen_recording(self, tmp_path: Path) -> None:
        helper = tmp_path / "desktop-use-vision"
        helper.write_bytes(b"bin")
        piper_bin = tmp_path / "piper"
        piper_bin.write_bytes(b"bin")
        piper_model = tmp_path / "en_GB-jarvis-medium.onnx"
        piper_model.write_bytes(b"onnx")
        piper_cfg = PiperSpeechConfig(binary_path=str(piper_bin), model_path=str(piper_model))

        def _granted(argv: Sequence[str], timeout: float) -> tuple[int, bytes, bytes]:
            del argv, timeout
            return 0, b'{"v":1,"verified":true,"dispatch_verify_ms":0}\n', b""

        def _denied(argv: Sequence[str], timeout: float) -> tuple[int, bytes, bytes]:
            del argv, timeout
            return 0, b'{"v":1,"error":"screen_recording_denied"}\n', b""

        ok_check = probe_desktop_environment(
            helper_path=str(helper),
            piper_config=piper_cfg,
            platform="darwin",
            runner=_granted,
        )
        assert ok_check.helper_found is True
        assert ok_check.screen_recording is True
        assert ok_check.piper_tts_configured is True

        denied_check = probe_desktop_environment(
            helper_path=str(helper),
            piper_config=piper_cfg,
            platform="darwin",
            runner=_denied,
        )
        assert denied_check.screen_recording is False
        assert any("Screen Recording" in note for note in denied_check.notes)

    def test_config_and_local_speech_provider_factories(self, tmp_path: Path) -> None:
        helper = tmp_path / "desktop-use-vision"
        helper.write_bytes(b"bin")
        piper_bin = tmp_path / "piper"
        piper_bin.write_bytes(b"bin")
        piper_model = tmp_path / "en_GB-jarvis-medium.onnx"
        piper_model.write_bytes(b"onnx")

        cfg = ResolvedConfig(
            desktop=DesktopSettings(
                enabled=True,
                helper_path=str(helper),
                approved_owners=["Calculator"],
            ),
            voice=VoiceSettings(
                stt_provider="apple",
                tts_provider="piper",
                apple_helper_path=str(helper),
                piper_bin=str(piper_bin),
                piper_model=str(piper_model),
            ),
        )
        assert cfg.desktop.enabled is True
        assert cfg.voice is not None
        stt = build_configured_stt_provider(cfg.voice)
        tts = build_configured_tts_provider(cfg.voice)
        assert isinstance(stt, AppleSpeechProvider)
        assert isinstance(tts, PiperSpeechProvider)

    def test_cli_desktop_status_json(self) -> None:
        runner = CliRunner()
        result = runner.invoke(app, ["desktop", "status", "--json"])
        assert result.exit_code == 0
        payload = json.loads(result.stdout)
        assert "platform_supported" in payload
        assert "helper_found" in payload
        assert "piper_tts_configured" in payload
