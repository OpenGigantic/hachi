"""On-device macOS Apple Speech adapter implementing Hachi's SpeechProvider protocol."""

from __future__ import annotations

import tempfile
from pathlib import Path
from typing import TYPE_CHECKING

from hachi.core.devices import AppleSpeechError, AppleSpeechTranscriber
from hachi.core.llm import Capability
from hachi.core.resilience import HealthRecorder, RetryPolicy, resilient_call

if TYPE_CHECKING:
    from hachi.core.resilience import ProviderHealth

_ALLOWED_SUFFIXES = frozenset({".wav", ".m4a", ".mp3", ".aac", ".flac", ".caf", ".aiff"})


class AppleSpeechProvider:
    """Expose on-device macOS 26 SpeechAnalyzer through Hachi's SpeechProvider contract.

    Offline transcription runs strictly on-device with zero network calls and
    remains completely independent of desktop computer-use sessions.
    """

    def __init__(
        self,
        *,
        transcriber: AppleSpeechTranscriber,
        retry_policy: RetryPolicy | None = None,
        provider_name: str = "apple-speech",
    ) -> None:
        self._transcriber = transcriber
        self._policy = retry_policy or RetryPolicy(max_attempts=1)
        self._recorder = HealthRecorder(provider_name, self._policy)
        self.name = provider_name

    def capabilities(self) -> set[Capability]:
        """Advertise on-device STT when the helper binary is available."""
        if self._transcriber.is_configured():
            return {Capability.SPEECH_TO_TEXT}
        return set()

    def transcribe(self, audio: bytes, **opts: object) -> str:
        """Transcribe raw audio bytes on-device using Apple SpeechAnalyzer."""
        if not audio:
            raise AppleSpeechError(
                "Audio payload is empty.",
                code="speech.empty_audio",
                http_status=400,
            )
        raw_suffix = str(opts.get("suffix") or ".wav").lower()
        suffix = raw_suffix if raw_suffix in _ALLOWED_SUFFIXES else ".wav"

        def _do() -> str:
            with tempfile.NamedTemporaryFile(suffix=suffix, delete=False) as tmp:
                tmp.write(audio)
                tmp_path = Path(tmp.name)
            try:
                result = self._transcriber.transcribe_file(tmp_path)
                return result.text
            finally:
                tmp_path.unlink(missing_ok=True)

        result_text: str = resilient_call(_do, self._policy, self._recorder)
        return result_text

    def synthesize(self, text: str, **opts: object) -> bytes:
        """Raise because AppleSpeechProvider is an STT-only adapter."""
        del text, opts
        raise AppleSpeechError(
            "AppleSpeechProvider supports speech-to-text only.",
            code="speech.tts_unsupported",
            http_status=400,
        )

    def health(self) -> ProviderHealth:
        """Return health metrics recorded by the resilience wrapper."""
        return self._recorder.snapshot()
