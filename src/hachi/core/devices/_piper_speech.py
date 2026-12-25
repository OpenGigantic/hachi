"""On-device Piper neural TTS synthesizer and inline Jarvis voice companion.

Keeps voice synthesis and playback strictly decoupled from desktop vision:
``PiperSpeechSynthesizer`` manages a warm resident Piper worker process so
sentence synthesis runs locally in ~45 to 70 ms without reloading the ONNX
model.  ``JarvisVoiceCompanion`` queues non-blocking spoken narration while
firing optional orb / echo-gating callbacks and draining live spoken steering
utterances from :class:`~hachi.core.devices.AppleSpeechListener`.
"""

from __future__ import annotations

import contextlib
import logging
import os
import queue
import select
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Self

from hachi.core.config import read_env
from hachi.core.errors import HachiError

if TYPE_CHECKING:
    from collections.abc import Callable, Sequence
    from types import TracebackType

    from hachi.core.devices._apple_speech import AppleOrbState, AppleSpeechListener

    PiperSynthesizeFn = Callable[[str], bytes]
    WavPlayerFn = Callable[[Path], None]

logger = logging.getLogger(__name__)

_MAX_SYNTHESIS_CHARS = 2000
_WROTE_MARKER = "Wrote "
_POLL_SLICE_SECONDS = 0.05


class PiperSpeechError(HachiError):
    """Domain error for local Piper neural TTS failures."""

    def __init__(
        self,
        detail: str,
        *,
        code: str = "speech.piper_error",
        http_status: int = 500,
    ) -> None:
        super().__init__(detail, code=code, http_status=http_status)


@dataclass(frozen=True, slots=True)
class PiperSpeechConfig:
    """Configuration for a local Piper ONNX neural voice (defaults match jarvis-rs)."""

    binary_path: str
    model_path: str
    config_path: str | None = None
    length_scale: float = 1.035
    noise_scale: float = 0.667
    noise_w_scale: float = 0.8
    sentence_silence: float = 0.24
    speaker: int | None = None
    timeout: float = 15.0

    @classmethod
    def from_env(cls) -> PiperSpeechConfig:
        """Resolve Piper binary and voice model paths from environment or installed bundle."""
        from hachi.core.devices._jarvis_bundle import default_jarvis_voice_path

        binary = read_env("HACHI_PIPER_BIN") or shutil.which("piper") or ""
        discovered = default_jarvis_voice_path()
        model = read_env("HACHI_PIPER_MODEL") or (str(discovered) if discovered is not None else "")
        cfg = read_env("HACHI_PIPER_CONFIG") or None
        raw_scale = read_env("HACHI_PIPER_LENGTH_SCALE")
        length_scale = 1.035
        if raw_scale:
            with contextlib.suppress(ValueError):
                length_scale = max(0.5, min(2.0, float(raw_scale)))
        return cls(
            binary_path=binary,
            model_path=model,
            config_path=cfg,
            length_scale=length_scale,
        )


@dataclass(frozen=True, slots=True)
class PiperSynthesisResult:
    """WAV payload and measured on-device synthesis latency."""

    audio_bytes: bytes
    latency_ms: float
    warm: bool


def _sanitize_utterance(text: str) -> str:
    collapsed = " ".join(part.strip() for part in text.splitlines() if part.strip())
    if not collapsed:
        raise PiperSpeechError(
            "Text to synthesize must not be empty.",
            code="speech.empty_text",
            http_status=400,
        )
    if len(collapsed) > _MAX_SYNTHESIS_CHARS:
        return collapsed[:_MAX_SYNTHESIS_CHARS]
    return collapsed


def _read_stderr_line(fd: int, deadline: float) -> str | None:
    buf = bytearray()
    while True:
        remaining = deadline - time.monotonic()
        if remaining <= 0.0:
            return None
        ready, _, _ = select.select([fd], [], [], min(remaining, _POLL_SLICE_SECONDS))
        if not ready:
            continue
        chunk = os.read(fd, 1)
        if not chunk:
            return buf.decode("utf-8", errors="replace") if buf else None
        if chunk == b"\n":
            return buf.decode("utf-8", errors="replace")
        buf.extend(chunk)


class PiperSpeechSynthesizer:
    """Warm resident local Piper TTS synthesizer with automatic cleanup.

    Starts a single ``piper -m <model> -d <tempdir>`` process on first synthesis
    so the ONNX voice stays loaded in memory across turns.
    """

    def __init__(
        self,
        config: PiperSpeechConfig,
        *,
        synthesizer: PiperSynthesizeFn | None = None,
    ) -> None:
        self._config = config
        self._override = synthesizer
        self._lock = threading.Lock()
        self._process: subprocess.Popen[bytes] | None = None
        self._temp_dir: tempfile.TemporaryDirectory[str] | None = None
        self._synthesized_count = 0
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

    def is_configured(self) -> bool:
        """Return whether the Piper binary and ONNX model are available locally."""
        if self._override is not None:
            return True
        if not self._config.binary_path or not self._config.model_path:
            return False
        return Path(self._config.binary_path).is_file() and Path(self._config.model_path).is_file()

    def synthesize_wav(self, text: str) -> PiperSynthesisResult:
        """Synthesize *text* into WAV bytes using the warm resident Piper worker."""
        cleaned = _sanitize_utterance(text)
        with self._lock:
            if self._closed:
                raise PiperSpeechError(
                    "Piper synthesizer has been closed.",
                    code="speech.piper_closed",
                )
            started = time.perf_counter()
            warm = self._synthesized_count > 0
            if self._override is not None:
                audio = self._override(cleaned)
                self._synthesized_count += 1
                elapsed = (time.perf_counter() - started) * 1000.0
                return PiperSynthesisResult(audio_bytes=audio, latency_ms=elapsed, warm=warm)

            proc = self._ensure_worker_locked()
            audio = self._synthesize_over_worker_locked(proc, cleaned)
            self._synthesized_count += 1
            elapsed = (time.perf_counter() - started) * 1000.0
            return PiperSynthesisResult(audio_bytes=audio, latency_ms=elapsed, warm=warm)

    def close(self) -> None:
        """Terminate the warm Piper worker and delete its temporary WAV directory."""
        with self._lock:
            self._closed = True
            self._stop_worker_locked()

    def _ensure_worker_locked(self) -> subprocess.Popen[bytes]:
        if self._process is not None and self._process.poll() is None:
            return self._process
        self._stop_worker_locked()
        if not self.is_configured():
            raise PiperSpeechError(
                "Piper binary or voice model is missing. "
                "Set HACHI_PIPER_BIN and HACHI_PIPER_MODEL.",
                code="speech.piper_not_configured",
                http_status=400,
            )
        self._temp_dir = tempfile.TemporaryDirectory(prefix="hachi-piper-")
        argv = [
            self._config.binary_path,
            "-m",
            self._config.model_path,
            "-d",
            self._temp_dir.name,
            "--length-scale",
            f"{self._config.length_scale:.3f}",
            "--noise-scale",
            f"{self._config.noise_scale:.3f}",
            "--noise-w-scale",
            f"{self._config.noise_w_scale:.3f}",
            "--sentence-silence",
            f"{self._config.sentence_silence:.2f}",
        ]
        if self._config.config_path:
            argv.extend(["-c", self._config.config_path])
        if self._config.speaker is not None:
            argv.extend(["-s", str(self._config.speaker)])
        try:
            self._process = subprocess.Popen(  # noqa: S603 - explicit argv to local piper binary
                argv,
                stdin=subprocess.PIPE,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.PIPE,
                bufsize=0,
            )
        except OSError as exc:
            self._stop_worker_locked()
            raise PiperSpeechError(
                f"Could not launch Piper TTS process: {exc}",
                code="speech.piper_launch_failed",
            ) from exc
        return self._process

    def _synthesize_over_worker_locked(
        self,
        proc: subprocess.Popen[bytes],
        cleaned: str,
    ) -> bytes:
        if proc.stdin is None or proc.stderr is None:
            raise PiperSpeechError("Piper worker pipes are unavailable.", code="speech.piper_pipe")
        try:
            proc.stdin.write((cleaned + "\n").encode("utf-8"))
            proc.stdin.flush()
        except OSError as exc:
            self._stop_worker_locked()
            raise PiperSpeechError(
                f"Failed writing utterance to Piper worker: {exc}",
                code="speech.piper_pipe",
            ) from exc

        deadline = time.monotonic() + self._config.timeout
        wav_path: Path | None = None
        stderr_fd = proc.stderr.fileno()
        while time.monotonic() < deadline:
            line = _read_stderr_line(stderr_fd, deadline)
            if line is None:
                break
            if _WROTE_MARKER in line:
                candidate = Path(line.split(_WROTE_MARKER, 1)[1].strip())
                if candidate.is_file():
                    wav_path = candidate
                    break
        if wav_path is None:
            self._stop_worker_locked()
            raise PiperSpeechError(
                "Piper worker timed out before writing synthesized audio.",
                code="speech.piper_timeout",
                http_status=504,
            )
        try:
            return wav_path.read_bytes()
        finally:
            wav_path.unlink(missing_ok=True)

    def _stop_worker_locked(self) -> None:
        proc = self._process
        self._process = None
        if proc is not None:
            for handle in (proc.stdin, proc.stderr):
                if handle is not None:
                    with contextlib.suppress(OSError):
                        handle.close()
            try:
                proc.wait(timeout=1.0)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait()
        if self._temp_dir is not None:
            with contextlib.suppress(OSError):
                self._temp_dir.cleanup()
            self._temp_dir = None


def format_steering_directive(utterances: Sequence[str]) -> str:
    """Format live spoken user utterances as a mid-exploration steering message."""
    cleaned = [u.strip() for u in utterances if u.strip()]
    if not cleaned:
        return ""
    joined = " ".join(cleaned)
    return (
        f"[Live voice guidance from user during exploration]: {joined}\n"
        "Incorporate this steering immediately on your next step and keep your "
        "reply concise."
    )


def drain_steering_notes(
    listener: AppleSpeechListener,
    *,
    max_events: int = 16,
    poll_timeout: float = 0.01,
) -> list[str]:
    """Drain any finalized spoken user utterances queued on *listener* without blocking."""
    finals: list[str] = []
    for _ in range(max_events):
        event = listener.read_event(timeout=poll_timeout)
        if event is None:
            break
        if event.event == "final" and event.text and event.text.strip():
            finals.append(event.text.strip())
    return finals


def _default_player_binary() -> str | None:
    if sys.platform == "darwin":
        return shutil.which("afplay")
    for candidate in ("paplay", "aplay", "mpv", "ffplay"):
        found = shutil.which(candidate)
        if found:
            return found
    return None


class JarvisVoiceCompanion:
    """Non-blocking inline Jarvis narrator with echo-gating and barge-in support.

    Runs synthesis and playback on one owned worker thread that is joined
    deterministically on ``close()`` so desktop observation and action dispatch
    never block on spoken audio.
    """

    def __init__(
        self,
        synthesizer: PiperSpeechSynthesizer,
        *,
        on_state_change: Callable[[AppleOrbState, str], None] | None = None,
        idle_state: AppleOrbState = "acting",
        player: WavPlayerFn | None = None,
        max_queue: int = 8,
    ) -> None:
        self._synthesizer = synthesizer
        self._on_state_change = on_state_change
        self._idle_state: AppleOrbState = idle_state
        self._custom_player = player
        self._player_bin = None if player is not None else _default_player_binary()
        self._queue: queue.Queue[tuple[str, str] | None] = queue.Queue(maxsize=max_queue)
        self._playback_lock = threading.Lock()
        self._active_playback: subprocess.Popen[bytes] | None = None
        self._closed = False
        self._spoken_count = 0
        self._worker = threading.Thread(
            target=self._run_loop,
            name="hachi-jarvis-voice",
            daemon=True,
        )
        self._worker.start()

    def __enter__(self) -> Self:
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        self.close()

    @property
    def spoken_count(self) -> int:
        """Return how many inline utterances have finished speaking."""
        return self._spoken_count

    def speak_inline(self, text: str, *, caption: str | None = None) -> bool:
        """Queue a non-blocking Jarvis utterance; drops oldest if queue is full."""
        stripped = text.strip()
        if self._closed or not stripped or not self._synthesizer.is_configured():
            return False
        display_caption = (caption or stripped)[:96]
        if self._queue.full():
            with contextlib.suppress(queue.Empty):
                self._queue.get_nowait()
                self._queue.task_done()
        try:
            self._queue.put_nowait((stripped, display_caption))
        except queue.Full:
            return False
        return True

    def barge_in(self) -> None:
        """Stop current audio playback and clear queued narration immediately."""
        while True:
            try:
                item = self._queue.get_nowait()
            except queue.Empty:
                break
            self._queue.task_done()
            if item is None:
                self._queue.put(None)
                break
        with self._playback_lock:
            proc = self._active_playback
            if proc is not None and proc.poll() is None:
                with contextlib.suppress(OSError):
                    proc.terminate()

    def wait_until_quiet(self, *, timeout: float = 10.0) -> bool:
        """Wait until all queued utterances finish speaking or *timeout* elapses."""
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if self._queue.unfinished_tasks == 0:
                return True
            time.sleep(0.02)
        return self._queue.unfinished_tasks == 0

    def close(self, *, drain: bool = False) -> None:
        """Stop the companion worker cleanly and join its thread."""
        if self._closed:
            return
        self._closed = True
        if drain:
            self.wait_until_quiet(timeout=10.0)
        else:
            self.barge_in()
        with contextlib.suppress(queue.Full):
            self._queue.put(None, timeout=1.0)
        self._worker.join(timeout=3.0)

    def _emit_state(self, state: AppleOrbState, caption: str) -> None:
        if self._on_state_change is None:
            return
        try:
            self._on_state_change(state, caption)
        except (HachiError, OSError, RuntimeError):
            logger.debug("Jarvis orb/state callback raised", exc_info=True)

    def _play_wav(self, wav_path: Path) -> None:
        if self._custom_player is not None:
            self._custom_player(wav_path)
            return
        if not self._player_bin:
            return
        argv = [self._player_bin, str(wav_path)]
        if Path(self._player_bin).name == "ffplay":
            argv = [self._player_bin, "-nodisp", "-autoexit", "-loglevel", "quiet", str(wav_path)]
        proc = subprocess.Popen(  # noqa: S603 - explicit argv to local platform audio player
            argv,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        with self._playback_lock:
            self._active_playback = proc
        try:
            proc.wait(timeout=30.0)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait()
        finally:
            with self._playback_lock:
                if self._active_playback is proc:
                    self._active_playback = None

    def _run_loop(self) -> None:
        while True:
            item = self._queue.get()
            if item is None:
                self._queue.task_done()
                return
            text, caption = item
            wav_path: Path | None = None
            try:
                result = self._synthesizer.synthesize_wav(text)
                with tempfile.NamedTemporaryFile(suffix=".wav", delete=False) as tmp:
                    tmp.write(result.audio_bytes)
                    wav_path = Path(tmp.name)
                self._emit_state("speaking", caption)
                self._play_wav(wav_path)
                self._spoken_count += 1
            except (PiperSpeechError, OSError):
                logger.debug("Jarvis inline speech skipped due to error", exc_info=True)
            finally:
                if wav_path is not None:
                    wav_path.unlink(missing_ok=True)
                self._emit_state(self._idle_state, "")
                self._queue.task_done()
