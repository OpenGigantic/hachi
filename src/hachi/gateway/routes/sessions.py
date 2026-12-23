"""The ``/sessions`` routes: create, list, read, message, close, interrupt, and stream a session."""

from __future__ import annotations

import logging
import secrets
from collections.abc import Callable, Sequence
from typing import Any

import anyio
from fastapi import APIRouter, HTTPException, Query, Request, params
from fastapi.responses import StreamingResponse

from hachi.core.runtime.forgetting import forget_taught_facts, open_stores
from hachi.core.security import person_attached, truncate_guarded
from hachi.gateway._startup import resolve_thread_limiter
from hachi.gateway.control_plane import GatewayControlPlane
from hachi.gateway.schemas.memory import TaughtFactItem, TaughtFactList
from hachi.gateway.schemas.sessions import (
    AlwaysAllowRequest,
    SessionCloseResponse,
    SessionCreateRequest,
    SessionCreateResponse,
    SessionEventsResponse,
    SessionInterruptResponse,
    SessionMessageRequest,
    SessionMessageResponse,
)
from hachi.gateway.session_stream import StreamWindow, session_event_stream
from hachi.gateway.session_view import SessionView
from hachi.gateway.shared_services import resolve_session_store
from hachi.gateway.slash_commands import handle_slash_command

_log = logging.getLogger(__name__)


def _build_augmented_prompt(prompt: str, attachment_ids: list[str]) -> str:
    """Append file-attachment context blocks to *prompt* (graceful: errors skipped)."""
    if not attachment_ids:
        return prompt
    try:
        from hachi.core.config import get_hachi_paths
        from hachi.core.sessions import ATTACHED_FILE
        from hachi.core.storage import FileMetaStore, LocalStorageProvider

        paths = get_hachi_paths()
        meta_store = FileMetaStore(paths.files_db)
        storage = LocalStorageProvider(paths.blobs_dir)

        parts: list[str] = []
        for file_id in attachment_ids[:5]:  # cap at 5 attachments per turn
            try:
                meta = meta_store.get(file_id)
                if meta is None:
                    continue
                # Attachment blocks below are injected into the model's context.
                # prose: off
                if meta.media_type.startswith("image/"):
                    blob_path = str(paths.blobs_dir / file_id)
                    parts.append(
                        f"[Attached image: {meta.name}]\n"
                        f"(Use the view_image tool with path: {blob_path})"
                    )
                elif meta.extracted_text_ref:
                    try:
                        with storage.open(meta.extracted_text_ref) as f:
                            text = f.read().decode("utf-8", errors="replace")
                        shown = truncate_guarded(text, 4096)
                        parts.append(f"{ATTACHED_FILE}{meta.name}]\n{shown}")
                    except Exception:
                        parts.append(f"[Attached file: {meta.name} — extraction pending]")
                else:
                    parts.append(
                        f"[Attached file: {meta.name} ({meta.media_type})] — no extracted text yet"
                    )
                # prose: on
            except Exception:
                continue
        if not parts:
            return prompt
        return prompt.rstrip() + "\n\n" + "\n\n".join(parts)
    except Exception:
        return prompt


def build_sessions_router(
    control_plane: GatewayControlPlane,
    _require_auth: Callable[[Request], str | None],
    protected_dependencies: Sequence[params.Depends],
    _check_session_ownership: Callable[[str, str | None], None],
) -> APIRouter:
    """Build the sessions router from what create_gateway_app passes in."""
    sessions = APIRouter(prefix="/sessions", tags=["sessions"], dependencies=protected_dependencies)
    _add_session_routes(sessions, control_plane, _require_auth, _check_session_ownership)
    _add_message_routes(sessions, control_plane, _require_auth, _check_session_ownership)
    _add_forget_routes(sessions, control_plane, _require_auth, _check_session_ownership)
    _add_control_routes(sessions, control_plane, _require_auth, _check_session_ownership)
    _add_history_routes(sessions, control_plane, _require_auth, _check_session_ownership)
    return sessions


def _filter_owned_sessions(
    all_sessions: object,
    control_plane: GatewayControlPlane,
    caller_hash: str,
) -> object:
    """Filter session records to legacy (NULL owner) or caller-owned entries."""
    if not isinstance(all_sessions, list):
        return all_sessions
    owned: list[dict[str, object]] = []
    for session in all_sessions:
        sid = session.get("session_id") or session.get("id") or ""
        if not sid:
            owned.append(session)
            continue
        owner = control_plane.get_session_owner(sid)
        if owner is None or secrets.compare_digest(owner, caller_hash):
            owned.append(session)
    return owned


def _add_session_routes(
    sessions: APIRouter,
    control_plane: GatewayControlPlane,
    _require_auth: Callable[[Request], str | None],
    _check_session_ownership: Callable[[str, str | None], None],
) -> None:
    """Add the routes that create, list, and read sessions."""

    @sessions.post("", response_model=SessionCreateResponse)
    async def create_session(payload: SessionCreateRequest, request: Request) -> Any:
        # boot_agent runs MCP subprocess spawns, so move off the event loop so
        # SSE keepalives and health checks stay responsive during boot.
        caller_hash = _require_auth(request)

        def _create() -> dict[str, Any]:
            created = control_plane.create_session(
                client_id=payload.client_id,
                surface=payload.surface,
                capabilities=payload.capabilities,
                protocol_version=payload.protocol_version,
            )
            # C1: stamp ownership immediately after creation so subsequent accesses
            # are gated.  When auth is disabled caller_hash is None, so skip stamping.
            if caller_hash is not None:
                control_plane.set_session_owner(created["session_id"], caller_hash)
            return created

        return await anyio.to_thread.run_sync(_create)

    @sessions.get("")
    async def list_sessions(request: Request, limit: int = Query(default=10, ge=1, le=100)) -> Any:
        # C1: filter sessions so a caller only sees sessions they own.
        # Legacy sessions (NULL owner) are always returned for backward compat.
        caller_hash = _require_auth(request)

        # B5+B7a: offload SQLite reads and bulk owner hydration off the event loop;
        # owner filtering runs inline after from the hydrated cache in O(1).
        def _fetch_sessions() -> object:
            if caller_hash is not None:
                control_plane.refresh_session_owners()
            return control_plane.recent_sessions(limit)

        all_sessions = await anyio.to_thread.run_sync(_fetch_sessions)
        if caller_hash is None:
            # No-auth mode: return everything.
            return all_sessions
        return _filter_owned_sessions(all_sessions, control_plane, caller_hash)

    @sessions.get("/{session_id}")
    async def get_session(session_id: str, request: Request) -> Any:
        caller_hash = _require_auth(request)

        def _read_state() -> object:
            target = SessionView(control_plane, session_id, caller_hash).target()
            _check_session_ownership(target, caller_hash)
            return control_plane.session_state(target)

        return await anyio.to_thread.run_sync(_read_state)


def _add_message_routes(
    sessions: APIRouter,
    control_plane: GatewayControlPlane,
    _require_auth: Callable[[Request], str | None],
    _check_session_ownership: Callable[[str, str | None], None],
) -> None:
    """Add the route that sends a message, or answers a slash command, in a session."""
    # A turn holds its thread while it waits for a person to answer an approval request.
    # Turns get threads of their own, so the routes that deliver the answer keep theirs.
    turn_threads = anyio.CapacityLimiter(resolve_thread_limiter())

    @sessions.post(
        "/{session_id}/messages",
        response_model=SessionMessageResponse,
        response_model_exclude_none=True,
    )
    async def post_message(
        session_id: str, payload: SessionMessageRequest, request: Request
    ) -> Any:
        return await anyio.to_thread.run_sync(
            _run_turn, session_id, payload, request, limiter=turn_threads
        )

    def _run_turn(
        session_id: str, payload: SessionMessageRequest, request: Request
    ) -> dict[str, Any]:
        caller_hash = _require_auth(request)
        sessions = control_plane.saved_sessions
        target = sessions.message_target(session_id, caller_hash) if sessions else session_id
        _check_session_ownership(target, caller_hash)
        # Ingress idempotency: a duplicate POST (client retry, reconnect, or
        # double-click) carrying the same key replays the prior turn's
        # response instead of re-running the whole turn (no double spend, no duplicate
        # side effects). The header wins over the body field; an absent key disables it.
        # One that arrives while the first still runs waits for its response (BB-432).
        idem_key = (request.headers.get("Idempotency-Key") or payload.idempotency_key or "").strip()
        with control_plane.running_turns.hold(target, idem_key):
            return _answer_once(session_id, target, payload, idem_key, caller_hash)

    def _answer_once(
        session_id: str,
        target: str,
        payload: SessionMessageRequest,
        idem_key: str,
        caller_hash: str | None,
    ) -> dict[str, Any]:
        store = resolve_session_store() if idem_key else None
        if store is not None:
            prior: dict[str, Any] | None = store.get_idempotent_response(target, idem_key)
            if prior is not None:
                return prior
        # Intercept slash commands before the LLM.
        slash_result: dict[str, Any] | None = handle_slash_command(control_plane, payload.prompt)
        if slash_result is not None:
            return slash_result
        if control_plane.saved_sessions is not None:
            control_plane.saved_sessions.resume(target, caller_hash)
        augmented = _build_augmented_prompt(payload.prompt, payload.attachment_ids)
        answering = control_plane.running_turns.answer({target, session_id}, idem_key or None)
        with person_attached(), answering as turn:
            result = control_plane.send_message(session_id=target, prompt=augmented)
        result.update(session_id=session_id, turn_id=turn.turn_id)
        # Persist only on success (send_message raises on failure → left retryable), and
        # not when the conversation was deleted while the turn ran (BB-471).
        sessions = control_plane.saved_sessions
        if store is not None and (sessions is None or sessions.find(target, caller_hash)):
            store.save_idempotent_response(target, idem_key, result)
        return result


def _add_forget_routes(
    sessions: APIRouter,
    control_plane: GatewayControlPlane,
    _require_auth: Callable[[Request], str | None],
    _check_session_ownership: Callable[[str, str | None], None],
) -> None:
    """Add the routes that delete a session and list what it taught Hachi."""

    @sessions.delete("/{session_id}", response_model=SessionCloseResponse)
    async def delete_session(session_id: str, request: Request, *, with_facts: bool = False) -> Any:
        """Close a session. Its saved id also deletes its history and what was made from it.

        Facts that Hachi learned from it stay, unless ``with_facts`` is true. Those that
        another conversation taught too always stay.
        """
        caller_hash = _require_auth(request)

        def _close() -> dict[str, Any]:
            view = SessionView(control_plane, session_id, caller_hash)
            _check_session_ownership(view.target(), caller_hash)
            closed = view.close()
            if with_facts:
                with open_stores() as stores:
                    forget_taught_facts(stores, session_id)
            return closed

        return await anyio.to_thread.run_sync(_close)

    @sessions.get("/{session_id}/facts")
    async def get_taught_facts(session_id: str, request: Request) -> TaughtFactList:
        """Return the facts that only this conversation taught Hachi, by its saved id."""
        caller_hash = _require_auth(request)

        def _read() -> TaughtFactList:
            view = SessionView(control_plane, session_id, caller_hash)
            _check_session_ownership(view.target(), caller_hash)
            with open_stores() as stores:
                taught = stores.memory.read_facts_of(session_id)
            return TaughtFactList(
                items=[TaughtFactItem(id=fact_id, text=text) for fact_id, text in taught.items()]
            )

        return await anyio.to_thread.run_sync(_read)


def _add_control_routes(
    sessions: APIRouter,
    control_plane: GatewayControlPlane,
    _require_auth: Callable[[Request], str | None],
    _check_session_ownership: Callable[[str, str | None], None],
) -> None:
    """Add the routes that interrupt and clean up sessions."""

    # POST /sessions/{session_id}/interrupt
    # Stops the live execution loop within about a second, so that
    # a browser Stop button or SSE disconnect actually cancels the server-side turn
    # instead of only closing the coroutine while the worker thread keeps running.
    @sessions.post("/{session_id}/interrupt", response_model=SessionInterruptResponse)
    async def interrupt_session(session_id: str, request: Request) -> Any:
        """Cancel the in-progress turn for a live session.

        The turn ends within about a second, also while it waits for the model, and keeps
        the text that had arrived. Its message request then returns with the outcome
        ``cancelled``. A tool that is running isn't interrupted, but the turn no longer
        waits for it.

        Returns ``{"interrupted": true}`` when the signal was delivered to a live
        session, and ``{"interrupted": false}`` when the session is not live or no
        in-process runtime is attached. It never returns a 5xx.
        """
        caller_hash = _require_auth(request)

        def _find_session() -> str:
            target = SessionView(control_plane, session_id, caller_hash).target()
            _check_session_ownership(target, caller_hash)
            return target

        return control_plane.interrupt(await anyio.to_thread.run_sync(_find_session))

    # POST /sessions/cleanup-empty
    # Deletes session rows that have no messages (ghost sessions accumulated before
    # session rows were created lazily).  Requires auth; returns {"removed": <int>}.
    @sessions.post("/cleanup-empty")
    async def cleanup_empty_sessions() -> Any:
        """Delete all empty sessions (no messages) from the SQLite store.

        Safe to call at any time. Sessions that are still booting (in memory with
        no messages yet) are not affected, because they have no database row yet.

        Returns:
            ``{"removed": <count>}``, the number of rows deleted.
        """

        def _delete_empty() -> int:
            try:
                from hachi.gateway.shared_services import ProcessSharedServices

                _shared = ProcessSharedServices.instance()
                if _shared is not None and hasattr(_shared, "session_store"):
                    _store = _shared.session_store
                    if _store is not None and hasattr(_store, "delete_empty_sessions"):
                        return int(_store.delete_empty_sessions())
                    return 0
                # Fallback: instantiate a fresh store (same DB file).
                from hachi.core.sessions import SessionStore

                return int(SessionStore().delete_empty_sessions())
            except Exception:
                _log.warning(
                    "cleanup_empty_sessions: failed to delete empty sessions", exc_info=True
                )
                return 0

        removed = await anyio.to_thread.run_sync(_delete_empty)
        return {"removed": removed}


def _persist_always_allow_rule(
    control_plane: GatewayControlPlane,
    _check_session_ownership: Callable[[str, str | None], None],
    session_id: str,
    caller_hash: str | None,
    payload: AlwaysAllowRequest,
) -> object:
    """Verify ownership (when not sentinel) and persist an always-allow rule."""
    if session_id != "current":
        _check_session_ownership(session_id, caller_hash)
    return control_plane.add_always_allow(session_id, payload.request, payload.action)


def _preflight_session_stream(
    view: SessionView,
    _check_session_ownership: Callable[[str, str | None], None],
    after: int,
) -> None:
    """Verify ownership and validate stream readability off the event loop."""
    _check_session_ownership(view.target(), view.caller_hash)
    view.read_events(after, 1)


def _add_history_routes(
    sessions: APIRouter,
    control_plane: GatewayControlPlane,
    _require_auth: Callable[[Request], str | None],
    _check_session_ownership: Callable[[str, str | None], None],
) -> None:
    """Add the routes for a session's messages, permissions, and events."""

    # GET /sessions/{session_id}/messages
    # Returns the durable transcript for a past (or live) session.  Sourced directly
    # from the SQLite SessionStore so it works even when the session is no longer active.
    # HTTP 404 when the session_id is unknown or has no persisted messages.
    @sessions.get("/{session_id}/messages")
    async def get_session_messages(
        session_id: str,
        request: Request,
        limit: int = Query(default=200, ge=1, le=1000),
    ) -> Any:
        """Return the durable message transcript for *session_id*.

        Sourced from the SQLite ``messages`` table so it works for historical
        sessions that are no longer active.  Messages are returned in chronological
        order (oldest first).

        Returns::

            {
              "session_id": "<id>",
              "messages": [
                {"id": <int>, "role": "user"|"assistant"|"tool",
                 "content": "...", "tool_name": null|"...", "timestamp": "<iso>"},
                ...
              ]
            }

        HTTP 404 when *session_id* is unknown or has no persisted messages.
        """
        caller_hash = _require_auth(request)

        # B5: session_transcript and cold ownership hydration hit SQLite, so
        # offload to a worker thread so SSE keepalives stay responsive.
        def _fetch_transcript() -> dict[str, object] | None:
            view = SessionView(control_plane, session_id, caller_hash)
            _check_session_ownership(view.target(), caller_hash)
            return view.transcript(limit)

        result = await anyio.to_thread.run_sync(_fetch_transcript)
        if result is None:
            raise HTTPException(status_code=404, detail=f"Session {session_id!r} not found")
        return result

    # POST /sessions/{session_id}/permissions/always-allow
    # The frontend posts to /sessions/current/permissions/always-allow, where "current" is a
    # sentinel that the server resolves to the most-recently-booted session (or ignores
    # ownership when running no-auth).  When the literal session_id exists in the connection
    # map the ownership check applies; for the "current" sentinel we skip it (no session to
    # own) and delegate resolution to the handler.
    @sessions.post("/{session_id}/permissions/always-allow")
    async def post_always_allow(
        session_id: str, payload: AlwaysAllowRequest, request: Request
    ) -> Any:
        """Persist a standing always-allow rule for the given request+action pair.

        The frontend sends ``session_id = "current"`` as a sentinel; the backend
        resolves it to the active session or persists the rule globally.

        Body: ``{"request": "<tool/path>", "action": "<operation>"}``
        """
        caller_hash = _require_auth(request)
        return await anyio.to_thread.run_sync(
            _persist_always_allow_rule,
            control_plane,
            _check_session_ownership,
            session_id,
            caller_hash,
            payload,
        )

    @sessions.get("/{session_id}/events", response_model=SessionEventsResponse)
    async def get_session_events(
        session_id: str,
        request: Request,
        after: int = Query(default=0, ge=0),
        limit: int = Query(default=100, ge=1, le=500),
    ) -> Any:
        caller_hash = _require_auth(request)

        # B5: thread the whole call so ownership hydration and history synthesis
        # stay off the event loop.
        def _read_events() -> dict[str, Any]:
            view = SessionView(control_plane, session_id, caller_hash)
            _check_session_ownership(view.target(), caller_hash)
            return view.read_events(after, limit)

        return await anyio.to_thread.run_sync(_read_events)

    @sessions.get("/{session_id}/stream")
    async def stream_session_events(
        session_id: str,
        request: Request,
        after: int = Query(default=0, ge=0),
        poll_interval: float = Query(default=1.0, ge=0.0, le=10.0),
        max_idle_cycles: int = Query(default=30, ge=1, le=600),
    ) -> StreamingResponse:
        """Server-Sent Events stream of runtime events, used instead of client polling.

        Each event names its turn. The first event of a turn, ``session.chat.started``, has
        the whole message in ``user_input`` and the sender's ``Idempotency-Key`` in
        ``request_id``. Every turn ends with one ``session.chat.completed`` or
        ``session.chat.failed``. A turn goes on when its readers leave.

        Pushes events as they arrive, then closes after ``max_idle_cycles`` idle
        polls. An EventSource reconnects on its own, so closing idle streams is cheap.
        Clients resume with the last ``id`` they saw via the ``after`` query param.
        """
        # C1 + ADR-0007: offload ownership hydration and stream preflight together
        # so SQLite history reads never block the event loop before streaming starts.
        caller_hash = _require_auth(request)
        view = SessionView(control_plane, session_id, caller_hash)
        await anyio.to_thread.run_sync(
            _preflight_session_stream, view, _check_session_ownership, after
        )

        window = StreamWindow(
            after=after, poll_interval=poll_interval, max_idle_cycles=max_idle_cycles
        )
        return StreamingResponse(
            session_event_stream(control_plane, request, session_id, window, view),
            media_type="text/event-stream",
            headers={"X-Accel-Buffering": "no", "Cache-Control": "no-cache"},
        )
