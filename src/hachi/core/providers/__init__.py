"""Provider adapters and the ProviderRegistry.

New vendor SDK imports MUST live only in the adapter modules under this package
(import-boundary rule, design doc 13 §4a / Gate-C A7).  ``core/llm/_client.py`` and
``core/devices/_voice.py`` are grandfathered exceptions.
"""

from hachi.core.providers._apple_speech_provider import AppleSpeechProvider
from hachi.core.providers._local_speech_factory import (
    build_apple_stt_provider,
    build_configured_stt_provider,
    build_configured_tts_provider,
    build_piper_tts_provider,
)
from hachi.core.providers._piper_speech_provider import PiperSpeechProvider
from hachi.core.providers.base import (
    AIProvider,
    Embedder,
    ExtractResult,
    SearchProvider,
    SearchResult,
    SpeechProvider,
    StorageProvider,
)
from hachi.core.providers.registry import ProviderRegistry

__all__ = [
    "AIProvider",
    "AppleSpeechProvider",
    "Embedder",
    "ExtractResult",
    "PiperSpeechProvider",
    "ProviderRegistry",
    "SearchProvider",
    "SearchResult",
    "SpeechProvider",
    "StorageProvider",
    "build_apple_stt_provider",
    "build_configured_stt_provider",
    "build_configured_tts_provider",
    "build_piper_tts_provider",
]
