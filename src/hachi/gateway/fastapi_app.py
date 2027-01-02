from __future__ import annotations

import hashlib
import logging
import secrets
import uuid
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

import anyio
from fastapi import (
    Depends,
    FastAPI,
    HTTPException,
    Request,
    status,
)
from fastapi.encoders import jsonable_encoder
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict
from starlette.exceptions import HTTPException as StarletteHTTPException
from starlette.responses import Response
from starlette.staticfiles import StaticFiles

# UC-PERM-006: approvals inbox REST surface. core/security/_approvals.py is a foundation
# module that is always present, so these imports are direct.
from hachi.core.config import read_env
from hachi.core.security import (
    RateLimiter,
)
from hachi.gateway._startup import resolve_thread_limiter
from hachi.gateway.control_plane import (
    GatewayControlPlane,
    GatewayProtocolError,
    GatewayUnavailableError,
    SessionExpiredError,
)
from hachi.gateway.errors import (
    error_response,
    http_exception_handler,
    register_conversation_error_handlers,
    register_local_error_handlers,
    register_provider_error_handlers,
)
from hachi.gateway.middleware import api_prefix
from hachi.gateway.middleware.json_text import JsonTextMiddleware
from hachi.gateway.middleware.page_navigation import PageNavigationMiddleware
from hachi.gateway.routes.approvals import build_approvals_router
from hachi.gateway.routes.authoring import build_authoring_router
from hachi.gateway.routes.channels import build_channels_router
from hachi.gateway.routes.config import build_config_router
from hachi.gateway.routes.files import build_files_router
from hachi.gateway.routes.integrations import (
    build_integrations_callback_router,
    build_integrations_router,
)
from hachi.gateway.routes.interactions import build_interactions_router
from hachi.gateway.routes.jarvis import build_jarvis_router
from hachi.gateway.routes.memory import build_memory_router
from hachi.gateway.routes.og import build_og_router
from hachi.gateway.routes.openai import build_openai_router
from hachi.gateway.routes.runs import build_runs_router
from hachi.gateway.routes.runtime import build_runtime_router
from hachi.gateway.routes.sessions import build_sessions_router
from hachi.gateway.routes.setup import build_setup_router
from hachi.gateway.routes.skills import build_skills_router
from hachi.gateway.routes.spend import build_spend_router
from hachi.gateway.routes.system import build_system_router
from hachi.gateway.routes.voice import build_voice_router
from hachi.gateway.routes.webhooks import register_webhook_routes

_log = logging.getLogger(__name__)


def _is_loopback_host(host: str) -> bool:
    """Return *True* when ``host`` is a loopback address (127.0.0.1 / ::1 / localhost)."""
    return host.strip().lower() in {"127.0.0.1", "localhost", "::1"}


def _int_env(name: str, default: int) -> int:
    raw = read_env(name)
    if raw is None or not raw.strip():
        return default
    try:
        val = int(raw.strip())
    except ValueError:
        return default
    if val <= 0:
        _log.warning("%s=%d must be positive; using default %d", name, val, default)
        return default
    return val


def _parse_allowlist(raw: str | None) -> set[str]:
    return {item.strip() for item in raw.split(",")} - {""} if raw else set()


def _validate_auth_configuration(
    auth_token: str | None,
    bind_host: str | None,
    *,
    allow_unauthenticated: bool,
) -> bool:
    """Validate gateway authentication settings and return whether auth is enabled."""
    no_auth_override = (read_env("HACHI_GATEWAY_NO_AUTH") or "").strip() == "1"
    allow_unauthenticated = allow_unauthenticated or (
        bind_host is None and (read_env("HACHI_GATEWAY_ALLOW_UNAUTHENTICATED") or "").strip() == "1"
    )

    if allow_unauthenticated and not auth_token and bind_host is not None:
        raise ValueError("Unauthenticated app construction is only allowed without a bind host.")

    if no_auth_override and bind_host is not None and not _is_loopback_host(bind_host):
        raise ValueError(
            f"HACHI_GATEWAY_NO_AUTH=1 is not permitted when binding to a non-loopback "
            f"host ('{bind_host}'). Remove the env var or bind to 127.0.0.1/::1/localhost."
        )

    if bind_host is not None and not _is_loopback_host(bind_host) and not auth_token:
        raise ValueError(
            f"Gateway cannot start on non-loopback host '{bind_host}' without an auth token. "
            "Set HACHI_GATEWAY_API_TOKEN (or HACHI_GATEWAY_API_TOKEN_FILE) before starting."
        )

    if not auth_token and not no_auth_override and not allow_unauthenticated:
        raise ValueError(
            "Gateway requires an auth token. Configure HACHI_GATEWAY_API_TOKEN, "
            "or explicitly enable unauthenticated mode for tests or schema export."
        )

    if no_auth_override:
        _log.warning(
            "HACHI_GATEWAY_NO_AUTH=1 is set: "
            "the gateway control plane is running WITHOUT authentication. "
            "Do NOT expose this gateway on a network-accessible interface."
        )
    return not no_auth_override


class RuntimeEventsResponseItem(BaseModel):
    """One runtime event; its fields depend on the event type."""

    model_config = ConfigDict(extra="allow")


class ConfigPayload(BaseModel):
    """A configuration document, as nested settings keys."""

    model_config = ConfigDict(extra="allow")


class MemoryFactDeleteResponse(BaseModel):
    """Response for DELETE /memory/facts/{fact_id}."""

    ok: bool


# Request models for the config, permissions, MCP, skills, and authoring routes


# ---------------------------------------------------------------------------
# Eval loop: interaction read and rating models
# ---------------------------------------------------------------------------


@asynccontextmanager
async def _lifespan(_app: FastAPI) -> AsyncIterator[None]:
    # B6: raise the AnyIO default threadpool limit (40) to accommodate concurrent
    # blocking REST reads (session list, message history, event history) without
    # queuing. Turns posted to a session run on threads of their own.
    anyio.to_thread.current_default_thread_limiter().total_tokens = resolve_thread_limiter()
    yield


class _SPAStaticFiles(StaticFiles):
    """StaticFiles with a history fallback for client-side routing.

    Starlette's ``html=True`` resolves directory-like paths to ``index.html``, but
    it does **not** fall back for arbitrary deep paths. A single-page app serves
    one entry document and routes on the client, so ``/conversation`` (a route,
    not a file) must return ``index.html`` or every refresh and every direct link
    is a 404.

    API prefixes and ``assets/`` are excluded so a missing endpoint or script reports 404
    rather than a confusing HTML body (BB-1482).
    """

    _NON_SPA_PREFIXES = api_prefix.NON_SPA_API_PREFIXES

    async def get_response(self, path: str, scope: Any) -> Response:
        try:
            return await super().get_response(path, scope)
        except StarletteHTTPException as exc:
            # Starlette hands over the path with OS separators, so on Windows an API
            # path arrives as "api\..." and must be normalized before the check (BB-125).
            posix_path = path.replace("\\", "/")
            is_api = posix_path.startswith(self._NON_SPA_PREFIXES) or bool(
                scope.get(api_prefix.API_PREFIXED_SCOPE_KEY)
            )
            if exc.status_code != 404 or is_api or posix_path.startswith("assets/"):
                raise
            page = await super().get_response("index.html", scope)
            page.headers["Cache-Control"] = "no-cache"
            return page


def create_gateway_app(
    control_plane: GatewayControlPlane,
    auth_token: str | None = None,
    *,
    bind_host: str | None = None,
    frontend_dist: Path | None = None,
    allow_unauthenticated: bool = False,
) -> FastAPI:
    """Create the Hachi gateway FastAPI application.

    Args:
        control_plane: The :class:`GatewayControlPlane` that backs all routes.
        auth_token: Bearer token required on all protected routes.  When *None*,
            app creation fails unless ``HACHI_GATEWAY_NO_AUTH=1`` is set for
            loopback use or ``allow_unauthenticated`` is explicitly enabled for
            tests and schema export.
        bind_host: The host address the server will bind to.  When supplied the
            function enforces the loopback-only constraint for NO_AUTH mode and
            rejects non-loopback binds without a token.  Omitting it does not
            disable authentication checks.
        frontend_dist: Path to the pre-built frontend ``dist`` directory.  When
            provided, the directory is mounted as a static files handler at the
            root ``/`` route after all API routes (used by ``hachi serve``).
            When *None* (default) no static files are mounted.
        allow_unauthenticated: Explicitly allow an app with no token.  Use only
            for tests and OpenAPI schema export; never serve such an app. The
            ``HACHI_GATEWAY_ALLOW_UNAUTHENTICATED=1`` environment setting is an
            equivalent explicit opt-in for test harnesses.

    Auth posture:
        All protected routes require ``Authorization: Bearer <token>``.
        Loopback binding does NOT exempt authentication: a localhost-only
        daemon is still reachable by any process on the same machine.
        The opt-out env flag ``HACHI_GATEWAY_NO_AUTH=1`` disables the
        check **only when the bind address is a loopback**.  Using
        NO_AUTH on a non-loopback host is a startup error.

    CORS posture:
        Allow-list is limited to local dev origins (localhost:5173/4173) or
        the caller-provided ``HACHI_CORS_ORIGINS`` env var.
        ``allow_origins=["*"]`` is intentionally NOT used together with
        credentials / auth headers, because that combination is a security anti-pattern.
    """
    _auth_enabled = _validate_auth_configuration(
        auth_token,
        bind_host,
        allow_unauthenticated=allow_unauthenticated,
    )

    app = FastAPI(title="Hachi Gateway", version="1.0.0", lifespan=_lifespan)

    app.add_middleware(JsonTextMiddleware)

    _raw_origins = read_env("HACHI_CORS_ORIGINS") or ""
    _cors_origins: list[str] = (
        [o.strip() for o in _raw_origins.split(",") if o.strip()]
        if _raw_origins.strip()
        else ["http://localhost:5173", "http://localhost:4173"]
    )
    # Security: allow_credentials=False because our stateless Bearer auth is header-based
    # and does not rely on cookies.  Using allow_origins=["*"] with credentials
    # would be a CORS misconfiguration; we keep the origin allow-list explicit.
    app.add_middleware(
        CORSMiddleware,
        allow_origins=_cors_origins,
        allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"],
        allow_headers=["Authorization", "Content-Type"],
        allow_credentials=False,
    )
    # Request-tracing middleware (pure ASGI, after CORS, before auth).
    # No-op when tracing is inactive; it only adds the `traceparent` response header,
    # so the OpenAPI schema does not change (check with `hachi gateway-openapi`).
    from hachi.gateway.middleware.trace import TraceMiddleware

    app.add_middleware(TraceMiddleware)

    class _AuthRequired(Exception):
        pass

    @app.exception_handler(_AuthRequired)
    async def _auth_required_handler(_request: Request, _exc: _AuthRequired) -> JSONResponse:
        return error_response(
            status_code=status.HTTP_401_UNAUTHORIZED,
            code="unauthorized",
            message="Missing or invalid bearer token",
        )

    def _require_auth(request: Request) -> str | None:
        """Enforce bearer-token authentication on protected routes.

        Auth is enforced when BOTH:
        - ``auth_token`` is non-empty (i.e. a token was configured/generated), AND
        - ``HACHI_GATEWAY_NO_AUTH=1`` is NOT set.

        Loopback binding does NOT exempt this check.
        The CLI layer guarantees a token: ``_start_gateway_server`` always
        generates/persists a token for loopback hosts, so ``auth_token`` is always
        truthy in normal operation.

        The startup guards in ``create_gateway_app`` ensure that:
        - ``NO_AUTH=1`` on a non-loopback host is a hard error before serving starts.
        - A non-loopback host without a token is a hard error before serving starts.
        - A loopback host with bind_host set and no token (and no NO_AUTH) is also a
          hard error.

        Tests that call ``create_gateway_app(cp)`` without a token AND without a
        bind_host continue to work: bind_host=None skips the startup guard, and
        here ``auth_token=None`` means no enforcement (e.g. pure unit tests).

        Returns:
            sha256 hex-digest of the caller's raw bearer token when auth is enforced
            and the credential is valid.  Returns ``None`` in no-auth mode or when
            running as a test helper without a configured token.  The digest is used
            for session-ownership checks (C1) without exposing the raw token in memory.
        """
        if not _auth_enabled:
            return None
        if not auth_token:
            # No token configured AND bind_host was None (unit-test / export path) →
            # no enforcement.  When bind_host was provided, startup guard 3 in
            # create_gateway_app already raised ValueError before the server started,
            # so production code never reaches here with bind_host set and no token.
            return None
        expected = f"Bearer {auth_token}"
        received = request.headers.get("Authorization", "")
        if not secrets.compare_digest(received.strip(), expected):
            raise _AuthRequired()
        raw_token = received.strip()[len("Bearer ") :].strip()
        # C1: return the sha256 digest so routes can compare ownership without
        # storing or comparing the raw bearer value.
        return hashlib.sha256(raw_token.encode()).hexdigest()

    app.exception_handler(StarletteHTTPException)(http_exception_handler)
    register_local_error_handlers(app)

    # Issue 1: SessionExpiredError must be registered BEFORE GatewayProtocolError
    # (it is a subclass).  HTTP 410 Gone tells the frontend the session existed but
    # is no longer active, and the client should create a new session.
    @app.exception_handler(SessionExpiredError)
    async def _session_expired_handler(_request: Request, exc: SessionExpiredError) -> JSONResponse:
        return error_response(
            status_code=410,
            code=exc.code,
            message=str(exc),
            details={"session_id": exc.session_id},
        )

    @app.exception_handler(GatewayProtocolError)
    async def _protocol_error_handler(_request: Request, exc: GatewayProtocolError) -> JSONResponse:
        return error_response(
            status_code=exc.http_status,
            code=getattr(exc, "code", "protocol_error"),
            message=str(exc),
        )

    @app.exception_handler(GatewayUnavailableError)
    async def _unavailable_error_handler(
        _request: Request, exc: GatewayUnavailableError
    ) -> JSONResponse:
        return error_response(status_code=503, code="service_unavailable", message=str(exc))

    register_provider_error_handlers(app)
    register_conversation_error_handlers(app)

    @app.exception_handler(RequestValidationError)
    async def _validation_error_handler(
        _request: Request, exc: RequestValidationError
    ) -> JSONResponse:
        return error_response(
            status_code=422,
            code="validation_error",
            message="Request validation failed",
            # A validator that raises ValueError leaves the exception in each error's
            # ctx; encode it the way FastAPI's own handler does (BB-353).
            details={"errors": jsonable_encoder(exc.errors())},
        )

    @app.exception_handler(Exception)
    async def _internal_error_handler(_request: Request, exc: Exception) -> JSONResponse:
        # Catch-all: prevents the LLM raising (e.g. 401 from a bad API key) from
        # returning a raw text/plain 500 that clients cannot parse.
        # Exception details (type, message, traceback) are logged server-side only and
        # never returned to the client to avoid leaking internal paths or secrets.
        import logging as _logging
        import traceback as _traceback

        correlation_id = str(uuid.uuid4())
        _logging.getLogger(__name__).error(
            "Internal error [%s]: %s\n%s",
            correlation_id,
            exc,
            _traceback.format_exc(),
        )
        return error_response(
            status_code=500,
            code="internal_error",
            message="An unexpected error occurred.",
            details={"correlation_id": correlation_id},
        )

    # All "protected" routes carry the auth dependency.
    # When auth_token is truthy AND HACHI_GATEWAY_NO_AUTH is not set,
    # _require_auth enforces the bearer check.  The auth_token is always
    # populated by the CLI layer.
    protected_dependencies = [Depends(_require_auth)]

    system = build_system_router(
        control_plane, frontend_dist, _require_auth, protected_dependencies
    )
    runtime_ops = build_runtime_router(control_plane, _require_auth, protected_dependencies)
    config = build_config_router(control_plane, protected_dependencies)
    setup = build_setup_router(control_plane, protected_dependencies)

    def _check_session_ownership(session_id: str, caller_hash: str | None) -> None:
        """Enforce C1 session-ownership policy.

        If the session has an owner set, the caller's token-hash must match.
        Legacy sessions (NULL owner) are accessible by any authenticated caller
        for backward compatibility.  In no-auth mode (caller_hash is None) all
        sessions are accessible.

        Args:
            session_id: The session being accessed.
            caller_hash: sha256 hex-digest returned by ``_require_auth``, or None
                in no-auth / test-helper mode.

        Raises:
            HTTPException: 403 if the caller does not own the session.
        """
        if caller_hash is None:
            # No-auth mode or unconfigured token: skip ownership check.
            return
        owner = control_plane.get_session_owner(session_id)
        if owner is not None and not secrets.compare_digest(owner, caller_hash):
            raise HTTPException(
                status_code=403,
                detail="access denied: session is owned by another caller",
            )

    sessions = build_sessions_router(
        control_plane, _require_auth, protected_dependencies, _check_session_ownership
    )

    # ------------------------------------------------------------------ #
    # Credential manager (BB-9)
    # Reserved namespace: cred:<name>  (system keys are never listed/deleted)
    # ------------------------------------------------------------------ #

    # ---- Multi-provider + routing admin routes ----

    openai_limiter = RateLimiter(_int_env("HACHI_OPENAI_RATE_LIMIT", 60), 60.0)
    openai_compat = build_openai_router(
        control_plane, _require_auth, protected_dependencies, openai_limiter
    )

    # Per-sender abuse protection for the externally-reachable webhook.
    channel_limiter = RateLimiter(_int_env("HACHI_CHANNEL_RATE_LIMIT", 30), 60.0)
    channel_allowlist = _parse_allowlist(read_env("HACHI_CHANNEL_ALLOWLIST"))
    channels_router = build_channels_router(
        control_plane, _require_auth, protected_dependencies, channel_limiter, channel_allowlist
    )

    approvals_router = build_approvals_router(
        control_plane, _require_auth, protected_dependencies, _check_session_ownership
    )

    # ==========================================
    # Web UI routes (#1–#6)
    # ==========================================

    skills_router = build_skills_router(control_plane, protected_dependencies)
    memory_router = build_memory_router(
        control_plane, _require_auth, protected_dependencies, _check_session_ownership
    )
    og_router = build_og_router(control_plane, protected_dependencies)
    authoring_router = build_authoring_router(control_plane, protected_dependencies)
    spend_router = build_spend_router(
        control_plane, _require_auth, protected_dependencies, _check_session_ownership
    )

    # ==========================================
    # OAuth 2.0 integration routes
    # ==========================================

    integrations_router = build_integrations_router(control_plane, protected_dependencies)
    integrations_callback_router = build_integrations_callback_router(control_plane)

    # ==========================================
    # Durable Runs routes (Initiative D)
    # ==========================================

    runs_router = build_runs_router(
        control_plane, _require_auth, protected_dependencies, _check_session_ownership
    )

    files_router = build_files_router(_require_auth, protected_dependencies)

    def _get_file_storage() -> Any:
        from hachi.core.config import get_hachi_paths
        from hachi.core.storage import LocalStorageProvider

        return LocalStorageProvider(get_hachi_paths().blobs_dir)

    voice_router = build_voice_router(protected_dependencies)
    jarvis_router = build_jarvis_router(protected_dependencies)

    # ==========================================
    # Eval loop: interaction read and rating
    # ==========================================

    interactions_router = build_interactions_router(
        control_plane, _require_auth, protected_dependencies, _check_session_ownership
    )

    app.include_router(integrations_router)
    app.include_router(integrations_callback_router)
    app.include_router(system)
    app.include_router(sessions)
    app.include_router(runtime_ops)
    app.include_router(config)
    app.include_router(setup)
    app.include_router(openai_compat)
    app.include_router(channels_router)
    app.include_router(approvals_router)
    app.include_router(skills_router)
    app.include_router(memory_router)
    app.include_router(og_router)
    app.include_router(authoring_router)
    app.include_router(spend_router)
    app.include_router(runs_router)
    app.include_router(files_router)
    app.include_router(voice_router)
    app.include_router(jarvis_router)
    app.include_router(interactions_router)
    register_webhook_routes(app, control_plane, protected_dependencies)

    if _auth_enabled:
        # Inject the bearer security scheme into the exported OpenAPI spec so
        # frontend clients and tools like Swagger UI know auth is required.
        def _custom_openapi() -> dict[str, Any]:
            if app.openapi_schema:
                return app.openapi_schema
            from fastapi.openapi.utils import get_openapi

            schema = get_openapi(
                title=app.title,
                version=app.version,
                routes=app.routes,
            )
            schema.setdefault("components", {}).setdefault("securitySchemes", {})["BearerAuth"] = {
                "type": "http",
                "scheme": "bearer",
            }
            for path_item in schema.get("paths", {}).values():
                for operation in path_item.values():
                    if not isinstance(operation, dict):
                        continue
                    operation.setdefault("security", [{"BearerAuth": []}])
                    operation.setdefault("responses", {}).setdefault(
                        "401", {"description": "Missing or invalid bearer token"}
                    )
            app.openapi_schema = schema
            return schema

        app.openapi = _custom_openapi  # type: ignore[method-assign]

    # Mount the pre-built frontend as a static SPA AFTER all API routes so that
    # API paths always win.
    #
    # `html=True` alone does NOT give client-side routing a history fallback;
    # it only resolves directory-like paths. Without the fallback every SPA route
    # (/conversation, /memory, …) returns 404 on refresh or direct link, because
    # there is no matching file on disk. `_SPAStaticFiles` falls back to
    # index.html for unknown non-API paths, which is what the router expects.
    # A test for this must check for the SPA document, not only the string
    # "Hachi", which the JSON descriptor at "/" also contains.
    if frontend_dist is not None:
        _dist = Path(frontend_dist)
        if _dist.is_dir():
            app.mount("/", _SPAStaticFiles(directory=str(_dist), html=True), name="frontend")
            # Four pages share a URL with an API route, which would win on a refresh.
            app.add_middleware(PageNavigationMiddleware)
            # The UI always calls "/api", so the gateway strips it when it serves the UI.
            # Added last, so it runs first and page loads can be told from "/api" calls.
            app.add_middleware(api_prefix.ApiPrefixMiddleware)
            _log.info("Frontend mounted from %s", _dist)
        else:
            _log.warning("frontend_dist '%s' is not a directory; skipping static mount", _dist)

    return app
