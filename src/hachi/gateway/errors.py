"""Build the gateway's error responses in the shared ``ErrorResponse`` shape."""

from __future__ import annotations

import logging
from http import HTTPStatus
from typing import TYPE_CHECKING, Any

import httpx
from fastapi.responses import JSONResponse

from hachi.core.config import SettingsFileError
from hachi.core.llm import LLMNotConfiguredError, ProviderReplyError
from hachi.core.security import redact_secrets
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


_UPSTREAM_TRANSIENT_STATUSES: frozenset[int] = frozenset({500, 502, 503, 504, 529})
_CLIENT_FORWARDED_STATUSES: frozenset[int] = frozenset({400, 401, 403, 404, 409, 422, 429})


def _failed_turn_response(*, status_code: int, code: str, message: str) -> JSONResponse:
    """Answer a request the model provider failed, and log why, with secrets removed."""
    logger.error("Model error: %s", redact_secrets(message)[0])
    return error_response(status_code=status_code, code=code, message=message)


def _extract_httpx_error_message(response: httpx.Response) -> str:
    """Pull a human-readable error message from an upstream provider HTTP response."""
    try:
        body: Any = response.json()
    except ValueError:
        body = None
    if isinstance(body, dict):
        err = body.get("error")
        if isinstance(err, dict) and isinstance(err.get("message"), str) and err["message"].strip():
            return str(err["message"]).strip()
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
    return f"AI provider returned HTTP {response.status_code}."


def _sdk_error_message(exc: BaseException) -> str:
    """Return the provider's own words from an Anthropic SDK status error, or nothing."""
    body = getattr(exc, "body", None)
    err = body.get("error") if isinstance(body, dict) else None
    message = err.get("message") if isinstance(err, dict) else None
    return message if isinstance(message, str) else ""


def failed_turn_message(exc: Exception) -> str:
    """Say why a turn failed, with secrets removed, for a chat that shows only text."""
    if isinstance(exc, httpx.HTTPStatusError):
        message = _extract_httpx_error_message(exc.response)
    else:
        message = _sdk_error_message(exc) or str(exc) or type(exc).__name__
    return redact_secrets(message)[0]


def _anthropic_error_response(exc: BaseException) -> JSONResponse:
    """Map an Anthropic SDK status error to an actionable gateway error response."""
    status_code = getattr(exc, "status_code", None) or 400
    message = _sdk_error_message(exc)
    if not message:
        message = getattr(exc, "message", None) or "AI provider request failed."
    if status_code in _UPSTREAM_TRANSIENT_STATUSES:
        return _failed_turn_response(
            status_code=503,
            code="provider_unavailable",
            message=f"AI provider temporarily unavailable: {message}",
        )
    client_status = status_code if status_code in _CLIENT_FORWARDED_STATUSES else 400
    return _failed_turn_response(status_code=client_status, code="provider_error", message=message)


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
            return _anthropic_error_response(exc)

    @app.exception_handler(LLMNotConfiguredError)
    async def _llm_not_configured_handler(
        _request: Request, exc: LLMNotConfiguredError
    ) -> JSONResponse:
        return _failed_turn_response(
            status_code=503,
            code="provider_not_configured",
            message=str(exc) or "No LLM provider is configured.",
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
        status_code = exc.response.status_code
        message = _extract_httpx_error_message(exc.response)
        if status_code in _UPSTREAM_TRANSIENT_STATUSES:
            return _failed_turn_response(
                status_code=503,
                code="provider_unavailable",
                message=f"AI provider temporarily unavailable: {message}",
            )
        client_status = status_code if status_code in _CLIENT_FORWARDED_STATUSES else 400
        return _failed_turn_response(
            status_code=client_status,
            code="provider_error",
            message=message,
        )

    @app.exception_handler(httpx.RequestError)
    async def _httpx_request_error_handler(
        _request: Request, exc: httpx.RequestError
    ) -> JSONResponse:
        detail = str(exc).strip() or type(exc).__name__
        return _failed_turn_response(
            status_code=503,
            code="provider_unavailable",
            message=f"AI provider unreachable: {detail}",
        )
