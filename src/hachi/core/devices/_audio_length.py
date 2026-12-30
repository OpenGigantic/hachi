"""How long a recording is, which is what speech to text is billed by."""

from __future__ import annotations

from typing import TYPE_CHECKING

from hachi.core.devices._voice import VoiceError, probe_audio_info

if TYPE_CHECKING:
    from pathlib import Path


def estimate_audio_minutes(size_bytes: int, media_type: str) -> float:
    """Estimate a recording's length from its size and a usual bit rate for its format.

    Args:
        size_bytes: The size of the recording.
        media_type: Its MIME type, such as ``audio/webm``, or a file extension.
    """
    kind = media_type.lower()
    # Approximate bitrate (kbps): webm/opus ~32, mp3 ~128, wav ~1411 (16-bit 44.1kHz stereo)
    if "webm" in kind or "ogg" in kind or "opus" in kind:
        kbps = 32.0
    elif "mp3" in kind or "mpeg" in kind:
        kbps = 128.0
    elif "wav" in kind:
        kbps = 1411.0
    elif "flac" in kind:
        kbps = 800.0
    else:
        kbps = 64.0  # conservative default
    return (size_bytes * 8) / (kbps * 1000) / 60.0


def read_audio_minutes(path: Path) -> float:
    """Return a recording's length: exact for PCM WAV, and an estimate for other formats.

    A missing file has no length. The speech client reports that it is missing.
    """
    try:
        info = probe_audio_info(path)
    except VoiceError:  # no file, or a WAV file that isn't PCM, which a server may still read
        return estimate_audio_minutes(path.stat().st_size if path.is_file() else 0, path.suffix)
    if info["probeable"]:
        return float(info["duration_seconds"]) / 60.0
    return estimate_audio_minutes(int(info["size_bytes"]), str(info["format"]))
