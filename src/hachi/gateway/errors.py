"""Build the gateway's error responses in the shared ``ErrorResponse`` shape."""

from __future__ import annotations

import errno
import logging
import os
import sqlite3
from http import HTTPStatus
from typing import TYPE_CHECKING, Any

import httpx
from fastapi.responses import JSONResponse

from hachi.core.config import InvalidCostCapError, SettingsFileError
from hachi.core.errors import RewindError
from hachi.core.llm import (
    LLMNotConfiguredError,
    ProviderReplyError,
    advise_on_refusal,
    explain_address_mistake,
    read_error,
    server_of,
)
from hachi.core.security import KeyStoreError, redact_secrets
from hachi.core.webhooks import WebhookError
from hachi.gateway.schemas.errors import ErrorResponse

if TYPE_CHECKING:
    from collections.abc import Mapping

    from fastapi import FastAPI, Request
    from starlette.exceptions import HTTPException as StarletteHTTPException

logger = logging.getLogger(__name__)

_HTTP_ERROR_CODES: dict[int, str] = {
    400: "bad_request",
    401: "unauthorized",
    403: "forbidden",
    404: "not_found",
    405: "method_not_allowed",
    409: "conflict",
    410: "gone",
    413: "payload_too_large",
    415: "unsupported_media_type",
    422: "validation_error",
    429: "rate_limited",
    502: "bad_gateway",
    503: "service_unavailable",
}

_STORAGE_ERRORS = {errno.ENOSPC, errno.EDQUOT, errno.EROFS, errno.EACCES, errno.EPERM}
_DATABASE_STORAGE_ERRORS = {
    sqlite3.SQLITE_FULL,
    sqlite3.SQLITE_READONLY,
    sqlite3.SQLITE_IOERR,
    sqlite3.SQLITE_CANTOPEN,
}


def _http_status_phrase(status_code: int) -> str:
    try:
        return HTTPStatus(status_code).phrase
    except ValueError:
        return "HTTP error"


def error_response(
    status_code: int,
    code: str,
    message: str,
    details: dict[str, Any] | None = None,
    *,
    headers: Mapping[str, str] | None = None,
) -> JSONResponse:
    """Return a JSON response whose body is an ``ErrorResponse``."""
    return JSONResponse(
        status_code=status_code,
        content=ErrorResponse(code=code, message=message, details=details).model_dump(mode="json"),
        headers=headers,
    )


async def settings_error_handler(_request: Request, exc: SettingsFileError) -> JSONResponse:
    """Say which file and key to fix, when the settings broke under a running gateway."""
    logger.error("Hachi can't use the settings: %s", exc.detail)
    message = f"Hachi can't use your settings file. {exc.detail}"
    return error_response(status_code=exc.http_status, code="invalid_settings", message=message)


async def cap_error_handler(_request: Request, exc: InvalidCostCapError) -> JSONResponse:
    """Name the variable that isn't a cap, instead of a chat without the cap (BB-373)."""
    logger.error("Hachi can't use a spending cap: %s", exc.detail)
    message = f"{exc.detail}. No conversation can start until you correct it and restart Hachi."
    return error_response(status_code=500, code="invalid_settings", message=message)


async def key_store_error_handler(_request: Request, exc: KeyStoreError) -> JSONResponse:
    """Say why a key wasn't saved or deleted. The answer leaves out the path (BB-784)."""
    message = f"{exc.outcome} {exc.detail}"
    logger.error("A key store refused: %s", message)
    return error_response(status_code=exc.http_status, code=exc.code, message=message)


async def storage_error_handler(
    _request: Request, exc: OSError | sqlite3.OperationalError
) -> JSONResponse:
    """Name the cause when Hachi can't use its own files, for example on a full disk (BB-707).

    Any other error of these types stays an unexpected one. The answer leaves out the path.
    """
    reason = _storage_reason(exc)
    if not reason:
        raise exc
    logger.error("Hachi can't use its files", exc_info=exc)
    message = (
        f"Hachi can't read or write one of its files: {reason}. "
        "Check the free space on the disk and the permissions of Hachi's folders."
    )
    return error_response(status_code=507, code="storage_unusable", message=message)


def _storage_reason(exc: OSError | sqlite3.OperationalError) -> str:
    """Return what is wrong with the disk or the folder, or nothing if that isn't the cause."""
    if isinstance(exc, OSError):
        return os.strerror(exc.errno) if exc.errno in _STORAGE_ERRORS else ""
    primary_code = getattr(exc, "sqlite_errorcode", 0) & 0xFF
    return str(exc) if primary_code in _DATABASE_STORAGE_ERRORS else ""


async def webhook_error_handler(_request: Request, exc: WebhookError) -> JSONResponse:
    """Turn typed webhook validation, signature, and replay errors into ``ErrorResponse``."""
    return error_response(status_code=exc.http_status, code=exc.code, message=exc.detail)


def register_local_error_handlers(app: FastAPI) -> None:
    """Register the handlers for Hachi's own settings, files, and databases."""
    app.exception_handler(SettingsFileError)(settings_error_handler)
    app.exception_handler(InvalidCostCapError)(cap_error_handler)
    app.exception_handler(KeyStoreError)(key_store_error_handler)
    app.exception_handler(WebhookError)(webhook_error_handler)
    app.exception_handler(OSError)(storage_error_handler)
    app.exception_handler(sqlite3.OperationalError)(storage_error_handler)


async def http_exception_handler(_request: Request, exc: StarletteHTTPException) -> JSONResponse:
    """Turn FastAPI and Starlette ``HTTPException`` raises into ``ErrorResponse``."""
    code = _HTTP_ERROR_CODES.get(exc.status_code, f"http_{exc.status_code}")
    raw_detail: Any = exc.detail
    details: dict[str, Any] | None = None

    if isinstance(raw_detail, dict):
        custom_code = raw_detail.get("code")
        if isinstance(custom_code, str) and custom_code:
            code = custom_code
        raw_message = raw_detail.get("message") or raw_detail.get("detail")
        message = (
            raw_message
            if isinstance(raw_message, str) and raw_message
            else _http_status_phrase(exc.status_code)
        )
        details = {str(k): v for k, v in raw_detail.items()}
    elif isinstance(raw_detail, str) and raw_detail:
        message = raw_detail
    elif raw_detail is not None:
        message = str(raw_detail)
        details = {"detail": raw_detail}
    else:
        message = _http_status_phrase(exc.status_code)

    return error_response(
        status_code=exc.status_code,
        code=code,
        message=message,
        details=details,
        headers=exc.headers,
    )


_LOOPBACK_HOSTS = frozenset({"127.0.0.1", "localhost", "::1"})
_KEY_REFUSED_STATUSES = frozenset({401, 403})
_UPSTREAM_TRANSIENT_STATUSES: frozenset[int] = frozenset({500, 502, 503, 504, 529})
_CLIENT_FORWARDED_STATUSES: frozenset[int] = frozenset({400, 401, 403, 404, 409, 422, 429})


def _failed_turn_response(*, status_code: int, code: str, message: str) -> JSONResponse:
    """Answer a request the model provider failed, and log why, with secrets removed."""
    shown, _ = redact_secrets(message)
    logger.error("Model error: %s", shown)
    return error_response(status_code=status_code, code=code, message=shown)


def _extract_httpx_error_message(response: httpx.Response) -> str:
    """Pull a human-readable error message from an upstream provider HTTP response."""
    try:
        body: Any = response.json()
    except (ValueError, httpx.StreamError):  # Not JSON, or a stream that nobody has read.
        body = None
    if isinstance(body, dict):
        err = body.get("error")
        if isinstance(err, dict) and isinstance(err.get("message"), str) and err["message"].strip():
            return read_error(err)
        if isinstance(err, str) and err.strip():
            return err.strip()
        msg = body.get("message") or body.get("detail")
        if isinstance(msg, str) and msg.strip():
            return msg.strip()
    try:
        raw = response.text.strip()
    except (httpx.ResponseNotRead, httpx.StreamError):
        raw = ""
    if raw:
        return raw[:300]
    return _status_alone(response)


def _status_alone(response: httpx.Response) -> str:
    return f"AI provider returned HTTP {response.status_code}."


def _find_reason(exc: BaseException, response: httpx.Response) -> str:
    """Return the provider's own words, which the Anthropic SDK keeps in the error's body."""
    body = getattr(exc, "body", None)
    err = body.get("error") if isinstance(body, dict) else None
    message = err.get("message") if isinstance(err, dict) else None
    if isinstance(message, str) and message:
        return message
    return _extract_httpx_error_message(response)


def failed_turn_message(exc: BaseException) -> str:
    """Return why a turn failed, in the words that its sender gets, with secrets removed."""
    response = getattr(exc, "response", None)
    if (
        isinstance(response, httpx.Response)
        and response.status_code in _UPSTREAM_TRANSIENT_STATUSES
    ):
        message = f"AI provider temporarily unavailable: {_find_reason(exc, response)}"
    else:
        message = explain_failed_call(exc)
    return redact_secrets(message)[0]


def _provider_status_response(status_code: int, exc: BaseException) -> JSONResponse:
    """Map an HTTP error of the model provider to an actionable gateway error response."""
    message = failed_turn_message(exc)
    if status_code in _UPSTREAM_TRANSIENT_STATUSES:
        return _failed_turn_response(status_code=503, code="provider_unavailable", message=message)
    client_status = status_code if status_code in _CLIENT_FORWARDED_STATUSES else 400
    return _failed_turn_response(status_code=client_status, code="provider_error", message=message)


def explain_failed_call(exc: BaseException) -> str:
    """Say in one sentence why a call to the model failed, and what to do next if Hachi knows."""
    # Both HTTP errors and the Anthropic SDK's own carry the request and the response.
    response, request = getattr(exc, "response", None), _find_request(exc)
    if isinstance(response, httpx.Response):
        reason = _find_reason(exc, response)
        status = response.status_code
        if status in _KEY_REFUSED_STATUSES:
            return (
                f"The model provider refused the API key (status {status}: {reason}). "
                "Run hachi quickstart to enter another one."
            )
        if reason == _status_alone(response):
            return reason
        advice = advise_on_refusal(status, reason)
        return f"The model provider answered with status {status}: {reason} {advice}".rstrip()
    # The SDK says only "Connection error.", and its cause says what happened.
    mistake = explain_address_mistake(exc.__cause__ or exc) or explain_address_mistake(exc)
    if mistake:
        return f"{mistake}."
    if request is None:
        return str(exc).strip() or type(exc).__name__
    return _explain_silence(exc, request)


def _explain_silence(exc: BaseException, request: httpx.Request) -> str:
    """Say that nothing answered *request*, and what to check."""
    reason = str(exc.__cause__ or exc).strip() or type(exc.__cause__ or exc).__name__
    server = server_of(request.url)
    if request.url.host in _LOOPBACK_HOSTS:
        return (
            f"The model server at {server} doesn't answer ({reason}). "
            "Start it, or run hachi quickstart to choose another provider."
        )
    return (
        f"Hachi can't reach {server} ({reason}). "
        "Check your network, then run hachi doctor --live to test the connection."
    )


def _find_request(exc: BaseException) -> httpx.Request | None:
    """Return the request that failed, or None when *exc* isn't about a request."""
    try:
        request = getattr(exc, "request", None)
    except RuntimeError:  # httpx raises it when nobody attached the request.
        return None
    return request if isinstance(request, httpx.Request) else None


def _unreachable_response(exc: Exception) -> JSONResponse:
    """Answer a request whose model call never got an answer."""
    return _failed_turn_response(
        status_code=503, code="provider_unavailable", message=failed_turn_message(exc)
    )


def register_provider_error_handlers(app: FastAPI) -> None:
    """Register structured gateway handlers for LLM configuration and transport errors."""
    try:
        import anthropic
    except ImportError:  # pragma: no cover - present in runtime mode
        anthropic = None  # type: ignore[assignment]

    if anthropic is not None:

        @app.exception_handler(anthropic.APIStatusError)
        async def _anthropic_status_error_handler(
            _request: Request, exc: anthropic.APIStatusError
        ) -> JSONResponse:
            return _provider_status_response(exc.status_code, exc)

        @app.exception_handler(anthropic.APIConnectionError)
        async def _anthropic_connection_error_handler(
            _request: Request, exc: anthropic.APIConnectionError
        ) -> JSONResponse:
            return _unreachable_response(exc)

    @app.exception_handler(LLMNotConfiguredError)
    async def _llm_not_configured_handler(
        _request: Request, exc: LLMNotConfiguredError
    ) -> JSONResponse:
        return _failed_turn_response(
            status_code=503,
            code="provider_not_configured",
            message=str(exc),
        )

    @app.exception_handler(httpx.InvalidURL)
    async def _invalid_address_handler(_request: Request, exc: httpx.InvalidURL) -> JSONResponse:
        return _failed_turn_response(
            status_code=503, code="provider_not_configured", message=failed_turn_message(exc)
        )

    @app.exception_handler(ProviderReplyError)
    async def _provider_reply_error_handler(
        _request: Request, exc: ProviderReplyError
    ) -> JSONResponse:
        return _failed_turn_response(
            status_code=exc.http_status, code="provider_unavailable", message=exc.detail
        )

    @app.exception_handler(httpx.HTTPStatusError)
    async def _httpx_status_error_handler(
        _request: Request, exc: httpx.HTTPStatusError
    ) -> JSONResponse:
        return _provider_status_response(exc.response.status_code, exc)

    @app.exception_handler(httpx.RequestError)
    async def _httpx_request_error_handler(
        _request: Request, exc: httpx.RequestError
    ) -> JSONResponse:
        return _unreachable_response(exc)


def register_conversation_error_handlers(app: FastAPI) -> None:
    """Register the handler that returns a refused rewind as a 409 ``ErrorResponse``."""

    @app.exception_handler(RewindError)
    async def _rewind_error_handler(_request: Request, exc: RewindError) -> JSONResponse:
        return error_response(status_code=exc.http_status, code=exc.code, message=exc.detail)
