"""Offline unit tests for on-device Apple Speech transcriber, events, and provider."""

from __future__ import annotations

import json
import sys
from typing import TYPE_CHECKING

import pytest

from hachi.core.devices import (
    AppleSpeechError,
    AppleSpeechEvent,
    AppleSpeechTranscriber,
)
from hachi.core.llm import Capability
from hachi.core.providers import AppleSpeechProvider

if TYPE_CHECKING:
    from collections.abc import Sequence
    from pathlib import Path


class TestAppleSpeechTranscriber:
    """Verify offline SpeechAnalyzer CLI protocol parsing and error handling."""

    def test_transcribe_file_parses_valid_json_reply(self, tmp_path: Path) -> None:
        wav = tmp_path / "sample.wav"
        wav.write_bytes(b"RIFFdata")
        seen_argv: list[str] = []

        def fake_runner(argv: Sequence[str], timeout: float) -> tuple[int, bytes, bytes]:
            del timeout
            seen_argv.extend(argv)
            reply = json.dumps({"v": 1, "text": "open calculator", "latency_ms": 84.2}).encode()
            return 0, reply + b"\n", b""

        stt = AppleSpeechTranscriber("/tmp/fake-helper", locale="en_US", runner=fake_runner)
        result = stt.transcribe_file(wav)
        assert result.text == "open calculator"
        assert result.latency_ms == pytest.approx(84.2)
        assert "--transcribe-file" in seen_argv
        assert "--locale" in seen_argv

    def test_transcribe_file_raises_on_missing_file(self, tmp_path: Path) -> None:
        stt = AppleSpeechTranscriber("/tmp/fake-helper")
        with pytest.raises(AppleSpeechError) as exc_info:
            stt.transcribe_file(tmp_path / "missing.wav")
        assert exc_info.value.code == "speech.invalid_audio_file"

    def test_transcribe_file_maps_helper_refusal_code(self, tmp_path: Path) -> None:
        wav = tmp_path / "sample.wav"
        wav.write_bytes(b"RIFFdata")

        def fake_runner(argv: Sequence[str], timeout: float) -> tuple[int, bytes, bytes]:
            del argv, timeout
            return 0, b'{"v":1,"error":"speech_authorization_denied"}\n', b""

        stt = AppleSpeechTranscriber("/tmp/fake-helper", runner=fake_runner)
        with pytest.raises(AppleSpeechError) as exc_info:
            stt.transcribe_file(wav)
        assert exc_info.value.code == "speech.speech_authorization_denied"

    def test_speech_event_wire_schema_validates_strictly(self) -> None:
        raw = json.dumps(
            {
                "v": 1,
                "event": "final",
                "text": "compute 27 times 14",
                "state": "thinking",
                "latency_ms": 420.5,
            }
        )
        ev = AppleSpeechEvent.model_validate_json(raw)
        assert ev.event == "final"
        assert ev.text == "compute 27 times 14"
        assert ev.state == "thinking"
        assert ev.latency_ms == pytest.approx(420.5)


class TestAppleSpeechProvider:
    """Verify Hachi's SpeechProvider adapter remains decoupled and resilient."""

    def test_provider_transcribes_bytes_and_advertises_capability(self, tmp_path: Path) -> None:
        helper = tmp_path / "helper"
        helper.write_bytes(b"bin")

        def fake_runner(argv: Sequence[str], timeout: float) -> tuple[int, bytes, bytes]:
            del argv, timeout
            return 0, b'{"v":1,"text":"play latest gamerfleet video","latency_ms":51.0}\n', b""

        stt = AppleSpeechTranscriber(helper, runner=fake_runner)
        provider = AppleSpeechProvider(transcriber=stt)
        if sys.platform == "darwin":
            assert provider.capabilities() == {Capability.SPEECH_TO_TEXT}
        else:
            assert provider.capabilities() == set()

        text = provider.transcribe(b"RIFFaudio", suffix=".wav")
        assert text == "play latest gamerfleet video"

    def test_provider_rejects_empty_audio_and_tts(self, tmp_path: Path) -> None:
        stt = AppleSpeechTranscriber(tmp_path / "missing")
        provider = AppleSpeechProvider(transcriber=stt)
        with pytest.raises(AppleSpeechError) as empty_exc:
            provider.transcribe(b"")
        assert empty_exc.value.code == "speech.empty_audio"

        with pytest.raises(AppleSpeechError) as tts_exc:
            provider.synthesize("hello")
        assert tts_exc.value.code == "speech.tts_unsupported"
