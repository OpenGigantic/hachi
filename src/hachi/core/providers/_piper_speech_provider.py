"""Local Piper neural TTS adapter implementing Hachi's SpeechProvider protocol."""

from __future__ import annotations

from typing import TYPE_CHECKING

from hachi.core.devices import PiperSpeechError, PiperSpeechSynthesizer
from hachi.core.llm import Capability
from hachi.core.resilience import HealthRecorder, RetryPolicy, resilient_call

if TYPE_CHECKING:
    from hachi.core.resilience import ProviderHealth


class PiperSpeechProvider:
    """Expose local Piper neural TTS through Hachi's SpeechProvider contract.

    Synthesis runs strictly on-device with zero network calls and stays
    completely independent of desktop computer-use sessions.
    """

    def __init__(
        self,
        *,
        synthesizer: PiperSpeechSynthesizer,
        retry_policy: RetryPolicy | None = None,
        provider_name: str = "piper-tts",
    ) -> None:
        self._synthesizer = synthesizer
        self._policy = retry_policy or RetryPolicy(max_attempts=1)
        self._recorder = HealthRecorder(provider_name, self._policy)
        self.name = provider_name

    def capabilities(self) -> set[Capability]:
        """Advertise on-device TTS when the Piper binary and voice model exist."""
        if self._synthesizer.is_configured():
            return {Capability.TEXT_TO_SPEECH}
        return set()

    def transcribe(self, audio: bytes, **opts: object) -> str:
        """Raise because PiperSpeechProvider is a TTS-only adapter."""
        del audio, opts
        raise PiperSpeechError(
            "PiperSpeechProvider supports text-to-speech only.",
            code="speech.stt_unsupported",
            http_status=400,
        )

    def synthesize(self, text: str, **opts: object) -> bytes:
        """Synthesize *text* into local WAV audio bytes via the warm Piper worker."""
        del opts

        def _do() -> bytes:
            return self._synthesizer.synthesize_wav(text).audio_bytes

        audio: bytes = resilient_call(_do, self._policy, self._recorder)
        return audio

    def health(self) -> ProviderHealth:
        """Return health metrics recorded by the resilience wrapper."""
        return self._recorder.snapshot()
