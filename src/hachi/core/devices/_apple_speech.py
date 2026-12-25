"""On-device macOS 26 Apple Speech.framework transcriber and Swabble-style listener.

Keeps speech recognition decoupled from desktop computer use: callers interact
with :class:`AppleSpeechTranscriber` (offline audio files) and
:class:`AppleSpeechListener` (live wake-word / push-to-talk NDJSON stream with
optional Aurora orb state control).
"""

from __future__ import annotations

import contextlib
import json
import os
import select
import subprocess
import sys
import time
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Annotated, Literal, Self

from pydantic import BaseModel, ConfigDict, Field, TypeAdapter, ValidationError

from hachi.core.errors import HachiError

if TYPE_CHECKING:
    from collections.abc import Callable, Sequence
    from types import TracebackType

    CommandRunner = Callable[[Sequence[str], float], tuple[int, bytes, bytes]]

_MAX_FRAME_BYTES = 16384

AppleOrbState = Literal["idle", "heard", "thinking", "acting", "speaking", "stopped"]
SpeechEventKind = Literal["ready", "wake", "partial", "final", "state", "error"]


class AppleSpeechError(HachiError):
    """Domain error for on-device macOS Apple Speech failures."""

    def __init__(
        self,
        detail: str,
        *,
        code: str = "speech.apple_error",
        http_status: int = 500,
    ) -> None:
        super().__init__(detail, code=code, http_status=http_status)


class _WireFrame(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, frozen=True)
    v: Annotated[int, Field(ge=1, le=1)] = 1


class AppleSpeechEvent(_WireFrame):
    """One NDJSON event emitted by the local Apple Speech helper."""

    event: SpeechEventKind
    text: str | None = None
    state: AppleOrbState | None = None
    mic_level: float | None = None
    latency_ms: float | None = None
    error: str | None = None


class _TranscribeReply(_WireFrame):
    text: str
    latency_ms: float


class _ErrorReply(_WireFrame):
    error: str


_TRANSCRIBE_ADAPTER: TypeAdapter[_TranscribeReply | _ErrorReply] = TypeAdapter(
    _TranscribeReply | _ErrorReply
)


@dataclass(frozen=True, slots=True)
class AppleSpeechTranscript:
    """Offline transcription result with measured on-device latency."""

    text: str
    latency_ms: float


@dataclass(frozen=True, slots=True)
class AppleSpeechConfig:
    """Configuration for a live Swabble-style Apple Speech listener."""

    helper_path: str
    wake_word: str = "hachi"
    wake_enabled: bool = True
    steering: bool = False
    push_to_command: bool = False
    locale: str = "en_US"
    show_orb: bool = True


def _default_run_command(argv: Sequence[str], timeout: float) -> tuple[int, bytes, bytes]:
    proc = subprocess.run(  # noqa: S603 - explicit argv list to local native helper, no shell
        list(argv),
        capture_output=True,
        timeout=timeout,
        check=False,
    )
    return proc.returncode, proc.stdout, proc.stderr


def _read_jsonl_line(fd: int, deadline: float) -> bytes | None:
    buf = bytearray()
    while True:
        remaining = max(0.0, deadline - time.monotonic())
        ready, _, _ = select.select([fd], [], [], remaining)
        if not ready:
            return None
        chunk = os.read(fd, 1)
        if not chunk:
            return bytes(buf) if buf else None
        if chunk == b"\n":
            return bytes(buf)
        buf.extend(chunk)
        if len(buf) > _MAX_FRAME_BYTES:
            raise AppleSpeechError(
                "Apple Speech helper frame exceeded 16 KiB limit.",
                code="speech.frame_too_large",
            )


class AppleSpeechTranscriber:
    """Offline on-device macOS SpeechAnalyzer transcriber for local audio files."""

    def __init__(
        self,
        helper_path: str | Path,
        *,
        locale: str = "en_US",
        timeout: float = 30.0,
        runner: CommandRunner | None = None,
    ) -> None:
        self._helper_path = str(helper_path)
        self._locale = locale
        self._timeout = timeout
        self._runner: CommandRunner = runner or _default_run_command

    def is_configured(self) -> bool:
        """Return whether the native helper binary exists on this macOS host."""
        return sys.platform == "darwin" and Path(self._helper_path).is_file()

    def transcribe_file(self, audio_path: str | Path) -> AppleSpeechTranscript:
        """Transcribe a local audio file on-device via Apple SpeechAnalyzer."""
        target = Path(audio_path)
        if not target.is_file():
            raise AppleSpeechError(
                f"Audio file not found: {target}",
                code="speech.invalid_audio_file",
                http_status=400,
            )
        argv = [
            self._helper_path,
            "--transcribe-file",
            str(target),
            "--locale",
            self._locale,
        ]
        try:
            code, stdout, stderr = self._runner(argv, self._timeout)
        except subprocess.TimeoutExpired as exc:
            raise AppleSpeechError(
                "On-device Apple Speech transcription timed out.",
                code="speech.timeout",
                http_status=504,
            ) from exc
        except OSError as exc:
            raise AppleSpeechError(
                f"Could not launch Apple Speech helper: {exc}",
                code="speech.launch_failed",
            ) from exc

        line = stdout.strip().splitlines()[-1] if stdout.strip() else b""
        if not line:
            err_msg = stderr.decode("utf-8", errors="replace").strip() or f"exit {code}"
            raise AppleSpeechError(
                f"Apple Speech helper produced no reply ({err_msg}).",
                code="speech.empty_reply",
            )
        try:
            reply = _TRANSCRIBE_ADAPTER.validate_json(line)
        except ValidationError as exc:
            raise AppleSpeechError(
                "Apple Speech helper returned an invalid JSON reply.",
                code="speech.invalid_reply",
            ) from exc
        if isinstance(reply, _ErrorReply):
            raise AppleSpeechError(
                f"Apple Speech helper refused transcription: {reply.error}.",
                code=f"speech.{reply.error}",
            )
        return AppleSpeechTranscript(text=reply.text, latency_ms=reply.latency_ms)


class AppleSpeechListener:
    """Live Swabble-style wake-word / push-to-talk NDJSON listener over subprocess pipes."""

    _process: subprocess.Popen[bytes]
    _closed: bool

    def __init__(self, config: AppleSpeechConfig) -> None:
        if sys.platform != "darwin":
            raise AppleSpeechError(
                "Apple Speech live listener is only supported on macOS 26+.",
                code="speech.unsupported_platform",
                http_status=400,
            )
        argv = [
            config.helper_path,
            "--speech-pipe",
            "--wake-word",
            config.wake_word,
            "--locale",
            config.locale,
        ]
        if not config.wake_enabled:
            argv.append("--no-wake")
        if config.steering:
            argv.append("--steering")
        if config.push_to_command:
            argv.append("--push-to-command")
        if config.show_orb:
            argv.append("--orb")
        self._process = subprocess.Popen(  # noqa: S603 - explicit argv list to local native helper
            argv,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            bufsize=0,
        )
        self._closed = False

    def __enter__(self) -> Self:
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        self.close()

    def read_event(self, *, timeout: float = 0.25) -> AppleSpeechEvent | None:
        """Read the next NDJSON speech event, or ``None`` if no event arrived in time."""
        if self._closed or self._process.stdout is None:
            return None
        raw = _read_jsonl_line(self._process.stdout.fileno(), time.monotonic() + timeout)
        if raw is None:
            return None
        try:
            return AppleSpeechEvent.model_validate_json(raw)
        except ValidationError as exc:
            raise AppleSpeechError(
                "Apple Speech listener emitted a malformed event frame.",
                code="speech.invalid_event",
            ) from exc

    def set_state(self, state: AppleOrbState, *, caption: str = "") -> None:
        """Update echo-gating and Aurora orb state over the pipe."""
        self._send({"v": 1, "op": "set_state", "state": state, "caption": caption})

    def flush(self) -> None:
        """Force immediate utterance endpointing (useful for push-to-talk release)."""
        self._send({"v": 1, "op": "flush"})

    def stop(self) -> None:
        """Request a clean listener stop."""
        if not self._closed:
            self._send({"v": 1, "op": "stop"})

    def close(self) -> None:
        """Stop and reap the local speech helper subprocess."""
        if self._closed:
            return
        with contextlib.suppress(AppleSpeechError):
            self._send({"v": 1, "op": "stop"})
        self._closed = True
        for handle in (self._process.stdin, self._process.stdout):
            if handle is not None:
                handle.close()
        try:
            self._process.wait(timeout=0.5)
        except subprocess.TimeoutExpired:
            self._process.kill()
            self._process.wait()

    def _send(self, payload: dict[str, object]) -> None:
        if self._closed or self._process.stdin is None:
            raise AppleSpeechError(
                "Apple Speech listener is closed.",
                code="speech.listener_closed",
            )
        encoded = json.dumps(payload, separators=(",", ":")).encode("utf-8") + b"\n"
        try:
            self._process.stdin.write(encoded)
            self._process.stdin.flush()
        except OSError as exc:
            raise AppleSpeechError(
                f"Failed writing to Apple Speech listener: {exc}",
                code="speech.pipe_broken",
            ) from exc
