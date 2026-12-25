"""Factories for on-device Apple Speech STT and local Piper TTS providers."""

from __future__ import annotations

import shutil
from typing import TYPE_CHECKING

from hachi.core.config import read_env
from hachi.core.devices import (
    AppleSpeechTranscriber,
    PiperSpeechConfig,
    PiperSpeechSynthesizer,
    resolve_desktop_helper_path,
)
from hachi.core.providers._apple_speech_provider import AppleSpeechProvider
from hachi.core.providers._piper_speech_provider import PiperSpeechProvider

if TYPE_CHECKING:
    from hachi.core.providers.speech import (
        ElevenLabsSpeechProvider,
        OpenAICompatibleSpeechProvider,
    )
    from hachi.core.resilience import RetryPolicy


def _cfg_str(cfg: object | None, key: str) -> str | None:
    if cfg is None:
        return None
    val = cfg.get(key) if isinstance(cfg, dict) else getattr(cfg, key, None)
    return val if isinstance(val, str) and val.strip() else None


def _cfg_float(cfg: object | None, key: str, default: float) -> float:
    if cfg is None:
        return default
    val = cfg.get(key) if isinstance(cfg, dict) else getattr(cfg, key, None)
    if isinstance(val, int | float) and not isinstance(val, bool):
        return float(val)
    return default


def build_apple_stt_provider(
    voice_cfg: object | None = None,
    *,
    retry_policy: RetryPolicy | None = None,
) -> AppleSpeechProvider:
    """Build an on-device :class:`AppleSpeechProvider` from settings or env."""
    configured_helper = _cfg_str(voice_cfg, "apple_helper_path")
    resolved = resolve_desktop_helper_path(configured_helper)
    helper_str = str(resolved) if resolved is not None else (configured_helper or "")
    locale = _cfg_str(voice_cfg, "apple_locale") or read_env("HACHI_APPLE_SPEECH_LOCALE") or "en_US"
    transcriber = AppleSpeechTranscriber(helper_str, locale=locale)
    return AppleSpeechProvider(transcriber=transcriber, retry_policy=retry_policy)


def build_piper_tts_provider(
    voice_cfg: object | None = None,
    *,
    retry_policy: RetryPolicy | None = None,
) -> PiperSpeechProvider:
    """Build a local :class:`PiperSpeechProvider` from settings or env."""
    env_defaults = PiperSpeechConfig.from_env()
    binary = (
        _cfg_str(voice_cfg, "piper_bin") or env_defaults.binary_path or shutil.which("piper") or ""
    )
    model = _cfg_str(voice_cfg, "piper_model") or env_defaults.model_path
    cfg_path = _cfg_str(voice_cfg, "piper_config") or env_defaults.config_path
    length_scale = _cfg_float(voice_cfg, "piper_length_scale", env_defaults.length_scale)
    synth = PiperSpeechSynthesizer(
        PiperSpeechConfig(
            binary_path=binary,
            model_path=model,
            config_path=cfg_path,
            length_scale=length_scale,
        )
    )
    return PiperSpeechProvider(synthesizer=synth, retry_policy=retry_policy)


def build_configured_stt_provider(
    voice_cfg: object | None = None,
    *,
    retry_policy: RetryPolicy | None = None,
) -> AppleSpeechProvider | OpenAICompatibleSpeechProvider:
    """Return the configured STT provider (`apple` on-device or OpenAI-compatible)."""
    if _cfg_str(voice_cfg, "stt_provider") == "apple":
        return build_apple_stt_provider(voice_cfg, retry_policy=retry_policy)
    from hachi.core.providers.speech import build_stt_provider

    return build_stt_provider(voice_cfg, retry_policy=retry_policy)


def build_configured_tts_provider(
    voice_cfg: object | None = None,
    *,
    retry_policy: RetryPolicy | None = None,
) -> PiperSpeechProvider | OpenAICompatibleSpeechProvider | ElevenLabsSpeechProvider:
    """Return the configured TTS provider (`piper` local, `elevenlabs`, or OpenAI)."""
    if _cfg_str(voice_cfg, "tts_provider") == "piper":
        return build_piper_tts_provider(voice_cfg, retry_policy=retry_policy)
    from hachi.core.providers.speech import build_tts_provider

    return build_tts_provider(voice_cfg, retry_policy=retry_policy)
