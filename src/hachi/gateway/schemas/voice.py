"""Request and response models for the ``/voice`` routes."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field


class VoiceSpeakBody(BaseModel):
    """Body for POST /voice/speak."""

    model_config = ConfigDict(extra="ignore")

    text: str = Field(max_length=8000)
    voice: str | None = None
    model: str | None = None
    format: str = "mp3"
    provider: Literal["openai", "elevenlabs"] | None = None


class VoiceConfigBody(BaseModel):
    """Body for PUT /voice/config.

    Only the fields that are sent change. Null or an empty text clears one.
    """

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    stt_provider: Literal["openai"] | None = None
    stt_model: str | None = None
    stt_base_url: str | None = None
    stt_api_key_env: str | None = None
    tts_provider: Literal["openai", "elevenlabs"] | None = None
    tts_model: str | None = None
    tts_base_url: str | None = None
    tts_api_key_env: str | None = None
    tts_voice: str | None = None
    elevenlabs_api_key_env: str | None = None
    elevenlabs_voice_id: str | None = None


class AvailableVoicesResponse(BaseModel):
    """What the Voice page offers to choose from."""

    tts_providers: list[Literal["openai", "elevenlabs"]]
    voices: list[str]


class VoiceConfigResponse(BaseModel):
    """The voice settings, with the names of the variables for keys and never a key.

    A name that is really a key shows as ``***``.

    Attributes:
        tts_voice: The voice in force, saved or not.
        stt_server: The address that recordings go to, or None when speech input is off.
        tts_server: The address that text for speech goes to, or None when there is none.
        configured: Whether speech works in at least one direction.
    """

    stt_provider: str
    stt_model: str | None
    stt_base_url: str | None
    stt_api_key_env: str | None
    stt_server: str | None
    tts_provider: Literal["openai", "elevenlabs"]
    tts_model: str | None
    tts_base_url: str | None
    tts_api_key_env: str | None
    tts_server: str | None
    tts_voice: str
    elevenlabs_api_key_env: str | None
    elevenlabs_voice_id: str | None
    available: AvailableVoicesResponse
    configured: bool
