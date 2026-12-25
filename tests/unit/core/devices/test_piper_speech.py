"""Unit tests for local Piper neural TTS, PiperSpeechProvider, and Jarvis companion."""

from __future__ import annotations

import threading
import time
from pathlib import Path
from typing import cast

import pytest

from hachi.core.devices import (
    AppleSpeechEvent,
    AppleSpeechListener,
    JarvisVoiceCompanion,
    PiperSpeechConfig,
    PiperSpeechError,
    PiperSpeechSynthesizer,
    drain_steering_notes,
    format_steering_directive,
)
from hachi.core.llm import Capability
from hachi.core.providers import PiperSpeechProvider, SpeechProvider


class _StubListener:
    def __init__(self, events: list[AppleSpeechEvent]) -> None:
        self._events = list(events)

    def read_event(self, *, timeout: float = 0.25) -> AppleSpeechEvent | None:
        del timeout
        return self._events.pop(0) if self._events else None


class TestPiperSpeech:
    def test_synthesizer_reports_unconfigured_when_paths_missing(self, tmp_path: Path) -> None:
        cfg = PiperSpeechConfig(
            binary_path=str(tmp_path / "missing-piper"),
            model_path=str(tmp_path / "missing.onnx"),
        )
        synth = PiperSpeechSynthesizer(cfg)
        assert not synth.is_configured()
        with pytest.raises(PiperSpeechError) as exc_info:
            synth.synthesize_wav("Hello")
        assert exc_info.value.code == "speech.piper_not_configured"

    def test_synthesizer_sanitizes_newlines_and_marks_warm_calls(self) -> None:
        seen: list[str] = []

        def _fake_synth(text: str) -> bytes:
            seen.append(text)
            return b"RIFF-fake-wav-" + text.encode("utf-8")

        cfg = PiperSpeechConfig(binary_path="/bin/true", model_path="/tmp/fake.onnx")
        with PiperSpeechSynthesizer(cfg, synthesizer=_fake_synth) as synth:
            first = synth.synthesize_wav("Good morning,\n  sir.\n")
            second = synth.synthesize_wav("Opening Chrome now.")

        assert first.warm is False
        assert second.warm is True
        assert seen == ["Good morning, sir.", "Opening Chrome now."]
        assert first.audio_bytes.startswith(b"RIFF-fake-wav-")

        with pytest.raises(PiperSpeechError) as exc_info:
            synth.synthesize_wav("After close")
        assert exc_info.value.code == "speech.piper_closed"

    def test_empty_text_raises_structured_error(self) -> None:
        cfg = PiperSpeechConfig(binary_path="/bin/true", model_path="/tmp/fake.onnx")
        synth = PiperSpeechSynthesizer(cfg, synthesizer=lambda _t: b"wav")
        with pytest.raises(PiperSpeechError) as exc_info:
            synth.synthesize_wav("   \n\t  ")
        assert exc_info.value.code == "speech.empty_text"

    def test_provider_implements_speech_provider_contract(self) -> None:
        cfg = PiperSpeechConfig(binary_path="/bin/true", model_path="/tmp/fake.onnx")
        synth = PiperSpeechSynthesizer(cfg, synthesizer=lambda t: b"WAV:" + t.encode("utf-8"))
        provider = PiperSpeechProvider(synthesizer=synth)

        assert isinstance(provider, SpeechProvider)
        assert provider.capabilities() == {Capability.TEXT_TO_SPEECH}
        assert provider.synthesize("Checking arXiv") == b"WAV:Checking arXiv"
        health = provider.health()
        assert health.available is True
        assert health.consecutive_failures == 0

        with pytest.raises(PiperSpeechError) as exc_info:
            provider.transcribe(b"raw-audio")
        assert exc_info.value.code == "speech.stt_unsupported"

    def test_jarvis_companion_speaks_inline_with_echo_gating_states(self) -> None:
        cfg = PiperSpeechConfig(binary_path="/bin/true", model_path="/tmp/fake.onnx")
        synth = PiperSpeechSynthesizer(cfg, synthesizer=lambda t: b"WAV:" + t.encode("utf-8"))
        played: list[bytes] = []
        states: list[tuple[str, str]] = []

        def _play(path: Path) -> None:
            played.append(path.read_bytes())

        with JarvisVoiceCompanion(
            synth,
            on_state_change=lambda st, cap: states.append((st, cap)),
            idle_state="acting",
            player=_play,
        ) as jarvis:
            assert jarvis.speak_inline("Opening Chrome.", caption="Opening Chrome")
            assert jarvis.speak_inline("Reading abstract.", caption="Reading abstract")
            assert jarvis.wait_until_quiet(timeout=5.0)
            assert jarvis.spoken_count == 2

        assert played == [b"WAV:Opening Chrome.", b"WAV:Reading abstract."]
        assert ("speaking", "Opening Chrome") in states
        assert ("speaking", "Reading abstract") in states
        assert states[-1] == ("acting", "")

    def test_jarvis_companion_barge_in_drops_queued_items(self) -> None:
        gate = threading.Event()
        started = threading.Event()
        played: list[bytes] = []

        def _slow_play(path: Path) -> None:
            started.set()
            gate.wait(timeout=2.0)
            played.append(path.read_bytes())

        cfg = PiperSpeechConfig(binary_path="/bin/true", model_path="/tmp/fake.onnx")
        synth = PiperSpeechSynthesizer(cfg, synthesizer=lambda t: t.encode("utf-8"))
        with JarvisVoiceCompanion(synth, player=_slow_play) as jarvis:
            jarvis.speak_inline("First sentence")
            assert started.wait(timeout=2.0)
            jarvis.speak_inline("Second sentence should be dropped")
            jarvis.barge_in()
            gate.set()
            time.sleep(0.05)
            assert jarvis.wait_until_quiet(timeout=2.0)

        assert played == [b"First sentence"]

    def test_drain_steering_notes_and_format_directive(self) -> None:
        stub = _StubListener(
            [
                AppleSpeechEvent(v=1, event="partial", text="skip"),
                AppleSpeechEvent(v=1, event="final", text="skip the ads and open paper two"),
                AppleSpeechEvent(v=1, event="state", state="thinking"),
                AppleSpeechEvent(v=1, event="final", text="check the authors too"),
            ]
        )
        notes = drain_steering_notes(cast("AppleSpeechListener", stub))
        assert notes == ["skip the ads and open paper two", "check the authors too"]
        directive = format_steering_directive(notes)
        assert "skip the ads and open paper two" in directive
        assert "check the authors too" in directive
        assert format_steering_directive(["   "]) == ""
