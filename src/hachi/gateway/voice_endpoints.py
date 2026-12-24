"""Voice gateway endpoints: transcribe, speak, and config management.

All functions in this module are **self-contained**: they build the required
speech provider internally from the effective config.  No ``app.state``
plumbing is required; the caller (FastAPI route handler) calls the
function and returns the result.

Usage::

    from hachi.gateway.voice_endpoints import transcribe, speak, voice_config, set_voice_config

Error contract:
    :class:`VoiceConfigError` is raised when the requested voice feature is not
    configured (e.g. no API key).  Routes map this to HTTP 503 with an
    actionable message so the UI can prompt the user to configure the [voice]
    section.
    :class:`~hachi.core.agent.SpendCapReachedError` is raised instead of sending a
    request that could cross the daily spending cap.  Routes map it to HTTP 402.
"""

from __future__ import annotations

import logging
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from typing import Any, Literal

from hachi.core.agent import DirectSpending, SpeechCall
from hachi.core.config import is_same_address, read_env
from hachi.core.devices import estimate_audio_minutes
from hachi.core.llm import Capability
from hachi.core.providers import STT_SETUP, TTS_SETUP, SpeechNotConfiguredError
from hachi.core.providers.speech import build_stt_provider, build_tts_provider
from hachi.gateway.provider_routing import HIDDEN_VALUE

logger = logging.getLogger(__name__)

# Supported TTS providers for the config response.
_SUPPORTED_TTS_PROVIDERS = ["openai", "elevenlabs"]

# Canonical OpenAI TTS voices.
_OPENAI_VOICES = ["alloy", "ash", "coral", "echo", "fable", "onyx", "nova", "sage", "shimmer"]

# The settings that the UI gets as they are saved, without the ones that have a default.
_MODEL_SETTINGS = ("stt_model", "tts_model")
_SHOWN_SETTINGS = (
    *_MODEL_SETTINGS,
    "stt_base_url",
    "stt_api_key_env",
    "tts_base_url",
    "tts_api_key_env",
    "tts_voice",
    "elevenlabs_api_key_env",
    "elevenlabs_voice_id",
)

# Formats the speak endpoint accepts (maps to the provider's fmt argument).
_AUDIO_FORMATS: dict[str, str] = {
    "mp3": "audio/mpeg",
    "opus": "audio/ogg; codecs=opus",
    "aac": "audio/aac",
    "flac": "audio/flac",
    "wav": "audio/wav",
}


class VoiceConfigError(RuntimeError):
    """Raised when a voice feature is unavailable because it is not configured.

    Routes catch this and return HTTP 503 with an actionable detail message.
    """


# ---------------------------------------------------------------------------
# Internal helpers
# ---------------------------------------------------------------------------


def _load_voice_cfg() -> Any | None:
    """Return the ``VoiceSettings`` from the effective config, or ``None``."""
    try:
        from hachi.core.config import load_effective_config

        cfg = load_effective_config()
        return cfg.voice  # VoiceSettings | None
    except Exception:
        logger.debug("Could not load voice config", exc_info=True)
        return None


@contextmanager
def _setup_errors() -> Iterator[None]:
    """Turn a missing speech server into the error that the routes answer with 503."""
    try:
        yield
    except SpeechNotConfiguredError as exc:
        raise VoiceConfigError(str(exc)) from exc


def _is_voice_configured(voice_cfg: Any | None) -> bool:
    """Return True when the user chose a server for STT or TTS, and its key is set."""
    return any(
        build(voice_cfg).capabilities() for build in (build_stt_provider, build_tts_provider)
    )


# ---------------------------------------------------------------------------
# Public endpoint helpers
# ---------------------------------------------------------------------------


def _record_voice_cost(modality: Literal["stt", "tts"], model: str, units: float) -> None:
    """Record voice cost without blocking; never propagates exceptions."""
    try:
        from hachi.core.llm import record_voice_usage

        record_voice_usage(modality, model, units)
    except Exception:  # noqa: BLE001
        logger.debug("Voice cost tracking skipped (record_voice_usage not yet available)")


def _check_cap(
    direction: Literal["stt", "tts"], provider: object, requested_model: str, units: float
) -> str:
    """Return the model to bill, unless the call could cross the daily spending cap.

    The provider knows which model it uses, such as ElevenLabs' own when the settings name
    none. *requested_model* is for a provider that doesn't say.

    Raises:
        SpendCapReachedError: If the cap is reached or the call would cross it.
    """
    model = str(getattr(provider, f"{direction}_model", "") or requested_model)
    server = str(getattr(provider, f"{direction}_url", ""))
    DirectSpending().check_speech(SpeechCall(direction, model, units, server))
    return model


def transcribe(
    audio_bytes: bytes,
    *,
    filename: str,
    content_type: str,
    model: str | None = None,
    language: str | None = None,
) -> dict[str, Any]:
    """Transcribe *audio_bytes* to text via the configured STT backend.

    Args:
        audio_bytes: Raw audio bytes from the upload.
        filename: Original filename (used to infer the format extension).
        content_type: MIME type of the audio (e.g. ``"audio/webm"``).
        model: Override the configured STT model (e.g. ``"whisper-1"``).
        language: Optional ISO-639-1 language hint (e.g. ``"en"``).

    Returns:
        A dict containing at least ``{"text": "…"}`` plus provider metadata.

    Raises:
        VoiceConfigError: When STT is not configured (no API key).
        SpendCapReachedError: If the call could cross the daily spending cap.
    """
    voice_cfg = _load_voice_cfg()

    if not _is_voice_configured(voice_cfg):
        raise VoiceConfigError(STT_SETUP)

    # If a model override is requested, temporarily shadow the setting.
    effective_cfg: Any = voice_cfg
    if model and voice_cfg is not None:
        try:
            effective_cfg = voice_cfg.model_copy(update={"stt_model": model})
        except AttributeError:
            pass  # Non-pydantic cfg object; provider will use its own default.
    elif model and voice_cfg is None:
        # No voice section at all: create a minimal dict so the provider picks up model.
        effective_cfg = {"stt_model": model}

    stt_provider = build_stt_provider(effective_cfg)
    # Determine effective STT model name for cost tracking.
    effective_model = model or getattr(voice_cfg, "stt_model", None) or "whisper-1"

    duration_minutes = estimate_audio_minutes(len(audio_bytes), content_type)
    effective_model = _check_cap("stt", stt_provider, effective_model, duration_minutes)

    with _setup_errors():
        text: str = stt_provider.transcribe(audio_bytes, media_type=content_type)

    # Record cost (fire-and-forget; never blocks or breaks the response).
    _record_voice_cost("stt", effective_model, duration_minutes)

    result: dict[str, Any] = {"text": text}
    if language:
        result["language"] = language
    return result


def speak(
    text: str,
    *,
    voice: str | None = None,
    model: str | None = None,
    fmt: str = "mp3",
    provider: str | None = None,
) -> tuple[bytes, str]:
    """Synthesize *text* to audio and return ``(audio_bytes, media_type)``.

    Args:
        text: The text to convert to speech.
        voice: Override the configured TTS voice (provider-specific identifier).
        model: Override the configured TTS model.
        fmt: Output audio format.  One of ``"mp3"`` (default), ``"opus"``,
            ``"aac"``, ``"flac"``, ``"wav"``.
        provider: Force a specific TTS provider (``"openai"`` or
            ``"elevenlabs"``).  Falls back to the configured
            ``tts_provider`` when ``None``.

    Returns:
        ``(audio_bytes, media_type)``: the raw audio and its MIME type.

    Raises:
        VoiceConfigError: When TTS is not configured.
        SpendCapReachedError: If the call could cross the daily spending cap.
    """
    voice_cfg = _load_voice_cfg()

    if not _is_voice_configured(voice_cfg):
        raise VoiceConfigError(TTS_SETUP)

    effective_cfg: Any = voice_cfg
    update_fields: dict[str, Any] = {}
    if model:
        update_fields["tts_model"] = model
    if update_fields and voice_cfg is not None:
        try:
            effective_cfg = voice_cfg.model_copy(update=update_fields)
        except AttributeError:
            pass
    elif update_fields and voice_cfg is None:
        effective_cfg = update_fields

    tts_provider = build_tts_provider(effective_cfg, provider=provider)
    # Determine effective TTS model name for cost tracking.
    effective_model = model or getattr(voice_cfg, "tts_model", None) or "tts-1"
    effective_model = _check_cap("tts", tts_provider, effective_model, len(text))
    with _setup_errors():
        audio_bytes: bytes = tts_provider.synthesize(text, voice=voice, fmt=fmt)

    # Record cost (fire-and-forget; never blocks or breaks the response).
    _record_voice_cost("tts", effective_model, float(len(text)))

    # Normalize format to canonical MIME type.
    media_type = _AUDIO_FORMATS.get(fmt.lower(), "audio/mpeg")
    return audio_bytes, media_type


def speak_stream(
    text: str,
    *,
    voice: str | None = None,
    model: str | None = None,
    fmt: str = "mp3",
    provider: str | None = None,
    chunk_size: int = 8192,
) -> tuple[Iterator[bytes], str]:
    """Synthesize *text* via TTS and stream the bytes as they arrive.

    When the provider/underlying httpx call supports streaming (i.e. the bytes
    are produced incrementally), the first chunk is yielded before the full clip
    is available.  Falls back to returning the buffered bytes from :func:`speak`
    when the provider does not natively stream; the gateway route then pipes
    those bytes through a generator so the FastAPI ``StreamingResponse`` signature
    stays identical.

    Returns:
        ``(iterator_of_bytes_chunks, media_type)``

    Raises:
        VoiceConfigError: When TTS is not configured.
        SpendCapReachedError: If the call could cross the daily spending cap.
    """
    voice_cfg = _load_voice_cfg()

    if not _is_voice_configured(voice_cfg):
        raise VoiceConfigError(TTS_SETUP)

    effective_cfg: Any = voice_cfg
    update_fields: dict[str, Any] = {}
    if model:
        update_fields["tts_model"] = model
    if update_fields and voice_cfg is not None:
        try:
            effective_cfg = voice_cfg.model_copy(update=update_fields)
        except AttributeError:
            pass
    elif update_fields and voice_cfg is None:
        effective_cfg = update_fields

    tts_provider = build_tts_provider(effective_cfg, provider=provider)
    effective_model = model or getattr(voice_cfg, "tts_model", None) or "tts-1"
    effective_model = _check_cap("tts", tts_provider, effective_model, len(text))
    media_type = _AUDIO_FORMATS.get(fmt.lower(), "audio/mpeg")

    # Try native streaming via the provider's httpx request if supported.
    # OpenAI /audio/speech supports streaming; we detect it by checking if the
    # provider exposes a ``synthesize_stream`` method.
    if hasattr(tts_provider, "synthesize_stream"):
        try:
            raw_stream = tts_provider.synthesize_stream(text, voice=voice, fmt=fmt)

            def _tracked_stream() -> Iterator[bytes]:
                yield from raw_stream
                # Record cost after the stream completes.
                _record_voice_cost("tts", effective_model, float(len(text)))

            return _tracked_stream(), media_type
        except Exception:  # noqa: BLE001
            logger.debug("synthesize_stream failed, falling back to buffered speak")

    # Fallback: buffer via speak() and pipe through a generator.
    with _setup_errors():
        audio_bytes = tts_provider.synthesize(text, voice=voice, fmt=fmt)
    _record_voice_cost("tts", effective_model, float(len(text)))

    def _buf_stream() -> Iterator[bytes]:
        offset = 0
        while offset < len(audio_bytes):
            yield audio_bytes[offset : offset + chunk_size]
            offset += chunk_size

    return _buf_stream(), media_type


def voice_config() -> dict[str, Any]:
    """Return the voice settings for the UI, in the shape of ``VoiceConfigResponse``."""
    voice_cfg = _load_voice_cfg()
    saved = {name: getattr(voice_cfg, name, None) or None for name in _SHOWN_SETTINGS}
    for name in _MODEL_SETTINGS:
        if name not in getattr(voice_cfg, "model_fields_set", ()):
            saved[name] = None  # Its default isn't a choice: a variable counts more.
    for name, value in saved.items():
        if _is_key_as_name(name, value):
            saved[name] = HIDDEN_VALUE
    return {
        **saved,
        "stt_provider": getattr(voice_cfg, "stt_provider", None) or "openai",
        "tts_provider": getattr(voice_cfg, "tts_provider", None) or "openai",
        "tts_voice": saved["tts_voice"] or read_env("HACHI_TTS_VOICE") or "alloy",
        "stt_server": _find_server("stt", voice_cfg),
        "tts_server": _find_server("tts", voice_cfg),
        "available": {
            "tts_providers": _SUPPORTED_TTS_PROVIDERS,
            "voices": _OPENAI_VOICES,
        },
        "configured": _is_voice_configured(voice_cfg),
    }


def _find_server(direction: Literal["stt", "tts"], voice_cfg: Any | None) -> str | None:
    """Return the address that the direction of speech uses, or None when it has none."""
    build = build_stt_provider if direction == "stt" else build_tts_provider
    provider = build(voice_cfg)
    needed = Capability.SPEECH_TO_TEXT if direction == "stt" else Capability.TEXT_TO_SPEECH
    if needed not in provider.capabilities():
        return None
    return str(getattr(provider, f"{direction}_url", "")) or None


def _is_key_as_name(name: str, value: object) -> bool:
    """Whether the field for a variable's name holds something that can't be one."""
    return name.endswith("_api_key_env") and bool(value) and not str(value).isidentifier()


def _refuse_keys_as_names(patch: Mapping[str, Any]) -> None:
    """Stop a key from landing in the settings file, where the name of its variable belongs.

    Raises:
        VoiceConfigError: If a field for a variable holds something that can't be a name.
    """
    for name, value in patch.items():
        if _is_key_as_name(name, value):
            raise VoiceConfigError(
                f"{name} must be the name of an environment variable, such as OPENAI_API_KEY, "
                "and not the key itself"
            )


def _keep_keys_with_addresses(patch: dict[str, Any]) -> dict[str, Any]:
    """Return *patch*, which also clears the key name of a server that it replaces.

    A key belongs to the address it was set for, so a new address without the name of its
    key has none (BB-623).
    """
    voice_cfg = _load_voice_cfg()
    changes = dict(patch)
    for direction in ("stt", "tts"):
        address, key_name = f"{direction}_base_url", f"{direction}_api_key_env"
        if address not in patch or key_name in patch:
            continue
        variable = read_env(f"HACHI_{direction.upper()}_BASE_URL") or read_env("OPENAI_BASE_URL")
        old = getattr(voice_cfg, address, None) or variable
        if not is_same_address("openai", old, patch[address] or variable):
            changes[key_name] = None
    return changes


def set_voice_config(patch: dict[str, Any]) -> dict[str, Any]:
    """Persist voice config fields and return the updated config summary.

    Writes changes to ``~/.hachi/settings.toml`` via
    :func:`~hachi.core.config.write_global_config`.

    Accepted *patch* keys (all optional):
        - ``stt_provider``: ``"openai"``
        - ``tts_provider``: ``"openai"`` or ``"elevenlabs"``
        - ``tts_voice``: voice name / ID
        - ``stt_model``: model name
        - ``tts_model``: model name
        - ``stt_base_url``: custom STT endpoint base URL
        - ``tts_base_url``: custom TTS endpoint base URL
        - ``stt_api_key_env``: env-var name holding the STT key
        - ``tts_api_key_env``: env-var name holding the TTS key
        - ``elevenlabs_api_key_env``: env-var name for ElevenLabs key
        - ``elevenlabs_voice_id``: ElevenLabs voice ID

    An address that changes without ``*_api_key_env`` next to it also clears the name of the
    old address's key.

    Args:
        patch: Partial voice settings to merge. None or an empty text clears a field.

    Returns:
        The updated voice config summary from :func:`voice_config`.

    Raises:
        VoiceConfigError: If a value can't be used. Nothing is saved then.
    """
    from hachi.core.config import VoiceSettings, load_effective_config, write_global_config
    from hachi.gateway._net_guard import is_safe_outbound_url

    _refuse_keys_as_names(patch)
    # Validate base URLs if provided.
    for url_field in ("stt_base_url", "tts_base_url"):
        url_val = patch.get(url_field)
        if url_val:
            if not is_safe_outbound_url(str(url_val), allow_loopback=False):
                raise VoiceConfigError(
                    f"{url_field} resolves to a private or loopback address; "
                    "only public endpoints are allowed"
                )

    # Validate provider names if provided.
    _VALID_STT_PROVIDERS = {"openai"}
    _VALID_TTS_PROVIDERS = {"openai", "elevenlabs"}
    stt_provider_val = patch.get("stt_provider")
    if stt_provider_val is not None and str(stt_provider_val) not in _VALID_STT_PROVIDERS:
        raise VoiceConfigError(
            f"stt_provider {stt_provider_val!r} is not supported; "
            f"must be one of: {', '.join(sorted(_VALID_STT_PROVIDERS))}"
        )
    tts_provider_val = patch.get("tts_provider")
    if tts_provider_val is not None and str(tts_provider_val) not in _VALID_TTS_PROVIDERS:
        raise VoiceConfigError(
            f"tts_provider {tts_provider_val!r} is not supported; "
            f"must be one of: {', '.join(sorted(_VALID_TTS_PROVIDERS))}"
        )

    current = load_effective_config()
    current_voice = current.voice or VoiceSettings()

    # Apply supported patch fields.
    allowed_fields = {
        "stt_provider",
        "tts_provider",
        "tts_voice",
        "stt_model",
        "tts_model",
        "stt_base_url",
        "tts_base_url",
        "stt_api_key_env",
        "tts_api_key_env",
        "elevenlabs_api_key_env",
        "elevenlabs_voice_id",
    }
    update = _keep_keys_with_addresses(
        {k: v or None for k, v in patch.items() if k in allowed_fields}
    )
    if not update:
        return voice_config()

    new_voice = current_voice.model_copy(update=update)
    new_config = current.model_copy(update={"voice": new_voice})
    write_global_config(new_config)

    return voice_config()
