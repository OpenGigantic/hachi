"""Provider adapters and the ProviderRegistry.

New vendor SDK imports MUST live only in the adapter modules under this package
(import-boundary rule, design doc 13 §4a / Gate-C A7).  ``core/llm/_client.py`` and
``core/devices/_voice.py`` are grandfathered exceptions.
"""

from hachi.core.providers._speech_servers import (
    STT_SETUP,
    TTS_SETUP,
    SpeechNotConfiguredError,
    build_speech_to_text,
    build_text_to_speech,
)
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
    "SpeechProvider",
    "SearchProvider",
    "StorageProvider",
    "Embedder",
    "SearchResult",
    "ExtractResult",
    "ProviderRegistry",
    "STT_SETUP",
    "SpeechNotConfiguredError",
    "TTS_SETUP",
    "build_speech_to_text",
    "build_text_to_speech",
]
