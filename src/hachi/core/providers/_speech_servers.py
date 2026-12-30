"""Which server gets the user's recordings and text for speech, and with which key.

The user chooses it with a key for speech, or else by the OpenAI-compatible provider that
their settings name for chat. A key that is only in the environment isn't a choice (BB-1433).
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING

from hachi.core.config import VoiceSettings, read_env
from hachi.core.devices import SpeechToText, TextToSpeech
from hachi.core.errors import HachiError
from hachi.core.llm import ProviderAccess, find_provider_access

if TYPE_CHECKING:
    from hachi.core.config import ResolvedConfig

STT_SETUP = (
    "Speech-to-text is not configured. In settings.toml, under [voice], set stt_api_key_env "
    'to the name of the variable that holds your key, such as "OPENAI_API_KEY".'
)
TTS_SETUP = (
    "Text-to-speech is not configured. In settings.toml, under [voice], set tts_api_key_env "
    'to the name of the variable that holds your key, such as "OPENAI_API_KEY". '
    "For ElevenLabs, set elevenlabs_api_key_env instead."
)


class SpeechNotConfiguredError(HachiError, RuntimeError):
    """Raised when speech is needed and the user chose no server for it."""

    def __init__(self, setup: str) -> None:
        super().__init__(setup, code="speech.not_configured")


@dataclass(frozen=True, slots=True)
class _SpeechChoice:
    """What the user set for one direction of speech.

    Attributes:
        key_name: The variable that ``[voice]`` names for the key.
        key: The key in the variable that Hachi reads only for speech.
        address: The server's address, from ``[voice]`` or the variable for it.
    """

    key_name: str | None
    key: str | None
    address: str | None


def build_speech_to_text(config: ResolvedConfig) -> SpeechToText:
    """Build the transcriber for the server that the user chose.

    Without one, the transcriber has no key and ``is_configured`` returns False.
    """
    voice = config.voice or VoiceSettings()
    model = _saved(voice, "stt_model") or read_env("HACHI_STT_MODEL")
    choice = _SpeechChoice(
        key_name=voice.stt_api_key_env,
        key=_read_speech_key("HACHI_STT", voice.stt_base_url),
        address=voice.stt_base_url or read_env("HACHI_STT_BASE_URL"),
    )
    server = _choose_server(choice, model or voice.stt_model, config)
    if server is None:
        return SpeechToText(model=model)
    return SpeechToText(api_key=server.api_key, base_url=server.base_url, model=model)


def build_text_to_speech(config: ResolvedConfig, provider: str | None = None) -> TextToSpeech:
    """Build the OpenAI-compatible synthesizer for the server that the user chose.

    Without one, or when the provider is another kind such as ElevenLabs, the synthesizer
    has no key and ``is_configured`` returns False.

    Args:
        config: The settings.
        provider: The provider for this call. Defaults to the saved ``tts_provider``.
    """
    voice = config.voice or VoiceSettings()
    model = _saved(voice, "tts_model") or read_env("HACHI_TTS_MODEL")
    if (provider or voice.tts_provider) != "openai":
        return TextToSpeech(model=model)
    choice = _SpeechChoice(
        key_name=voice.tts_api_key_env,
        # This key belongs to the saved provider, which can be ElevenLabs.
        key=_read_speech_key("HACHI_TTS", voice.tts_base_url)
        if voice.tts_provider == "openai"
        else None,
        address=voice.tts_base_url or read_env("HACHI_TTS_BASE_URL"),
    )
    server = _choose_server(choice, model or voice.tts_model, config)
    speaker = voice.tts_voice or read_env("HACHI_TTS_VOICE")
    if server is None:
        return TextToSpeech(model=model, voice=speaker)
    return TextToSpeech(
        api_key=server.api_key, base_url=server.base_url, model=model, voice=speaker
    )


def _saved(voice: VoiceSettings, field: str) -> str | None:
    """Return a setting that the user saved, or None when it only has its default."""
    return getattr(voice, field) if field in voice.model_fields_set else None


def _read_speech_key(prefix: str, saved_address: str | None) -> str | None:
    """Return the key that Hachi reads only for speech, unless it belongs to another server.

    With an address next to it in the environment, it goes only there (BB-623).

    Args:
        prefix: How the variables for the direction start, such as ``HACHI_STT``.
        saved_address: The address that the user saved for the direction, if any.
    """
    address = read_env(f"{prefix}_BASE_URL")
    if saved_address and address and saved_address.rstrip("/") != address.rstrip("/"):
        return None
    return read_env(f"{prefix}_API_KEY")


def _choose_server(
    choice: _SpeechChoice, model: str, config: ResolvedConfig
) -> ProviderAccess | None:
    """Return the server that the user chose for speech, or None when they chose none."""
    key = (read_env(choice.key_name) if choice.key_name else None) or choice.key
    if key:
        # Chat also uses this address when the settings name none.
        return ProviderAccess(choice.address or read_env("OPENAI_BASE_URL"), key)
    if choice.key_name:
        return None
    chat = find_provider_access(config, model, vendor="openai")
    # A key goes only to the server it belongs to (BB-334).
    if chat and choice.address and choice.address.rstrip("/") != chat.base_url:
        return None
    return chat
