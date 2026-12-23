"""Pinned HTTP POST helpers for voice STT and TTS endpoints."""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING

import httpx

from hachi.core.security import ValidationResult, pin_url_candidates

if TYPE_CHECKING:
    from collections.abc import Callable


@dataclass(frozen=True, slots=True)
class TranscriptionCall:
    """Parameters for a single STT transcription POST request."""

    url: str
    raw: bytes
    filename: str
    data: dict[str, str]
    headers: dict[str, str]


@dataclass(frozen=True, slots=True)
class SynthesisCall:
    """Parameters for a single TTS synthesis POST request."""

    url: str
    payload: dict[str, object]
    headers: dict[str, str]


def post_pinned_multipart(
    client: httpx.Client,
    validation: ValidationResult,
    call: TranscriptionCall,
) -> tuple[int, str]:
    """POST multipart form data to validated IPs with deterministic fallback."""
    last_exc: httpx.ConnectError | httpx.ConnectTimeout | None = None
    files = {"file": (call.filename, call.raw)}
    for pinned_url, pinned_headers, extensions in pin_url_candidates(
        call.url, validation, call.headers
    ):
        try:
            resp = client.post(
                pinned_url,
                files=files,
                data=call.data,
                headers=pinned_headers,
                extensions=extensions,
            )
            return int(resp.status_code), str(resp.text)
        except (httpx.ConnectError, httpx.ConnectTimeout) as exc:
            last_exc = exc
    if last_exc is not None:
        raise last_exc
    raise httpx.ConnectError(f"no validated IP candidates for {call.url}")


def post_pinned_json(
    client: httpx.Client,
    validation: ValidationResult,
    call: SynthesisCall,
) -> tuple[int, bytes]:
    """POST JSON to validated IPs with deterministic fallback."""
    last_exc: httpx.ConnectError | httpx.ConnectTimeout | None = None
    for pinned_url, pinned_headers, extensions in pin_url_candidates(
        call.url, validation, call.headers
    ):
        try:
            resp = client.post(
                pinned_url,
                json=call.payload,
                headers=pinned_headers,
                extensions=extensions,
            )
            return int(resp.status_code), bytes(resp.content)
        except (httpx.ConnectError, httpx.ConnectTimeout) as exc:
            last_exc = exc
    if last_exc is not None:
        raise last_exc
    raise httpx.ConnectError(f"no validated IP candidates for {call.url}")


def run_transcriber(
    transcriber: Callable[[str, bytes, str, dict[str, str], dict[str, str]], tuple[int, str]],
    default_fn: Callable[[str, bytes, str, dict[str, str], dict[str, str]], tuple[int, str]],
    client_fn: Callable[[], httpx.Client],
    validation: ValidationResult,
    call: TranscriptionCall,
) -> tuple[int, str]:
    """Use pinned HTTP for the default transcriber or delegate to an injected one."""
    if transcriber is default_fn:
        return post_pinned_multipart(client_fn(), validation, call)
    return transcriber(call.url, call.raw, call.filename, call.data, call.headers)


def run_synthesizer(
    synthesizer: Callable[[str, dict[str, object], dict[str, str]], tuple[int, bytes]],
    default_fn: Callable[[str, dict[str, object], dict[str, str]], tuple[int, bytes]],
    client_fn: Callable[[], httpx.Client],
    validation: ValidationResult,
    call: SynthesisCall,
) -> tuple[int, bytes]:
    """Use pinned HTTP for the default synthesizer or delegate to an injected one."""
    if synthesizer is default_fn:
        return post_pinned_json(client_fn(), validation, call)
    return synthesizer(call.url, call.payload, call.headers)
