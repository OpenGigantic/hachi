"""The ``/files`` routes: upload a file, list files, and read one's metadata or content."""

from __future__ import annotations

from collections.abc import Callable, Sequence
from typing import IO, TYPE_CHECKING, Any

import anyio
from fastapi import APIRouter, File, HTTPException, Query, Request, UploadFile, params
from fastapi.responses import FileResponse

from hachi.core.runtime.job_handlers import extract_now
from hachi.core.storage import FileMeta, FileMetaStore, FilePipeline, resolve_media_type

if TYPE_CHECKING:
    from pathlib import Path


# Max upload size guard: read from [files] settings, fallback 50 MB.
def _files_max_bytes() -> int:
    try:
        from hachi.core.config import load_effective_config

        return int(load_effective_config().files.max_size_bytes)
    except Exception:
        return 50 * 1024 * 1024


def _files_allowed_types() -> set[str]:
    try:
        from hachi.core.config import load_effective_config

        return set(load_effective_config().files.allowed_types)
    except Exception:
        return set()


def _files_scan_hook() -> str:
    from hachi.core.config import load_effective_config
    from hachi.core.errors import HachiError

    try:
        return str(load_effective_config().files.scan_hook)
    except (HachiError, OSError, ValueError):
        return "noop"


def _get_file_pipeline() -> FilePipeline:
    """Build a FilePipeline from paths (one per request; lightweight)."""
    from hachi.core.config import get_hachi_paths
    from hachi.core.storage import LocalStorageProvider, resolve_scanner

    paths = get_hachi_paths()
    meta_store = FileMetaStore(paths.files_db, defer_init=True)
    storage = LocalStorageProvider(paths.blobs_dir, _files_max_bytes())
    return FilePipeline(
        meta_store=meta_store,
        storage=storage,
        scanner=resolve_scanner(_files_scan_hook()),
        allowed_types=_files_allowed_types(),
        max_size_bytes=_files_max_bytes(),
    )


def _get_file_meta_store() -> Any:
    from hachi.core.config import get_hachi_paths

    return FileMetaStore(get_hachi_paths().files_db, defer_init=True)


def _reject_path_traversal(file_id: str) -> None:
    """Raise 400 if *file_id* contains path traversal sequences."""
    if "/" in file_id or "\\" in file_id or ".." in file_id or not file_id:
        raise HTTPException(status_code=400, detail="Invalid file_id")


def _fetch_file_with_access(file_id: str, caller_hash: str | None) -> tuple[FileMeta | None, bool]:
    """Fetch a file's metadata and ownership in one query (worker-thread helper)."""
    store = _get_file_meta_store()
    if isinstance(store, FileMetaStore):
        return store.get_with_access(file_id, caller_hash)
    meta: FileMeta | None = store.get(file_id)
    if meta is None:
        return None, False
    return meta, bool(store.is_accessible(file_id, caller_hash))


def _list_accessible_files(caller_hash: str | None) -> list[FileMeta]:
    """List caller-accessible file metadata records (worker-thread helper)."""
    files: list[FileMeta] = _get_file_meta_store().list_all(owner_token_hash=caller_hash)
    return files


def _resolve_file_content(
    file_id: str, caller_hash: str | None
) -> tuple[FileMeta | None, bool, Path | None]:
    """Fetch metadata, verify access, and resolve the blob path off the event loop."""
    meta, accessible = _fetch_file_with_access(file_id, caller_hash)
    if (
        meta is None
        or not accessible
        or meta.status not in {"stored", "extracted", "indexed"}
        or meta.scan_status == "quarantined"
    ):
        return meta, accessible, None

    from hachi.core.config import get_hachi_paths

    blobs_root = get_hachi_paths().blobs_dir.resolve()
    blob_path = blobs_root / file_id
    if (
        blob_path.is_symlink()
        or not blob_path.exists()
        or not blob_path.resolve().is_relative_to(blobs_root)
    ):
        return meta, accessible, None
    return meta, accessible, blob_path


def _ingest_uploaded_stream(
    name: str,
    media_type: str,
    data: IO[bytes],
    caller_hash: str | None,
) -> FileMeta:
    """Store the file and read its text, which takes seconds for a long document."""
    pipeline = _get_file_pipeline()
    meta = pipeline.ingest(
        name=name,
        media_type=media_type,
        data=data,
        owner_token_hash=caller_hash,
    )
    return extract_now(meta)


def build_files_router(
    _require_auth: Callable[[Request], str | None],
    protected_dependencies: Sequence[params.Depends],
) -> APIRouter:
    """Build the files router from what create_gateway_app passes in."""
    # ------------------------------------------------------------------
    # File and attachment routes
    # POST   /files              multipart upload; returns FileMeta JSON
    # GET    /files              list caller-accessible file metadata records
    # GET    /files/{id}         get FileMeta for a single file
    # GET    /files/{id}/content stream raw bytes (FileResponse)
    # ------------------------------------------------------------------
    files_router = APIRouter(prefix="/files", tags=["files"], dependencies=protected_dependencies)
    _add_upload_routes(files_router, _require_auth)
    _add_read_routes(files_router, _require_auth)
    return files_router


def _add_upload_routes(
    files_router: APIRouter,
    _require_auth: Callable[[Request], str | None],
) -> None:
    """Add the route that uploads a file."""

    @files_router.post("", summary="Upload a file attachment")
    async def upload_file(
        request: Request,
        file: UploadFile = File(...),  # noqa: B008
        claimed_type: str | None = Query(default=None, alias="media_type"),
    ) -> FileMeta:
        """Store an uploaded file and read its text.

        Its name decides its type. The ``media_type`` parameter and the type of the form
        field count only when the name doesn't tell. If Hachi can't read the file's text,
        ``problem`` says why and what to do about it.
        """
        if file.filename is None:
            raise HTTPException(status_code=400, detail="Filename is required")

        caller_hash = _require_auth(request)
        media_type = resolve_media_type(file.filename, claimed_type or file.content_type or "")

        # Fast-path size check when Starlette already knows the spooled upload size.
        max_bytes = _files_max_bytes()
        if file.size is not None and file.size > max_bytes:
            raise HTTPException(
                status_code=413,
                detail=f"File exceeds maximum allowed size ({max_bytes} bytes)",
            )

        from hachi.core.storage import (
            FileTooLargeError,
            ScannerConfigurationError,
            ScannerExecutionError,
        )

        try:
            await file.seek(0)
            return await anyio.to_thread.run_sync(
                _ingest_uploaded_stream,
                file.filename,
                media_type,
                file.file,
                caller_hash,
            )
        except FileTooLargeError as exc:
            raise HTTPException(status_code=413, detail=str(exc)) from exc
        except (ScannerConfigurationError, ScannerExecutionError) as exc:
            raise HTTPException(status_code=exc.http_status, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        finally:
            await file.close()


def _add_read_routes(
    files_router: APIRouter,
    _require_auth: Callable[[Request], str | None],
) -> None:
    """Add the routes that list files and read one's metadata or content."""

    @files_router.get("", summary="List all file attachments")
    async def list_files(request: Request) -> list[FileMeta]:
        """Return stored file metadata records accessible to the caller, newest first."""
        caller_hash = _require_auth(request)
        return await anyio.to_thread.run_sync(_list_accessible_files, caller_hash)

    @files_router.get("/{file_id}", summary="Get file metadata")
    async def get_file_meta(file_id: str, request: Request) -> FileMeta:
        """Return the :class:`FileMeta` record for a single *file_id*."""
        _reject_path_traversal(file_id)
        caller_hash = _require_auth(request)
        meta, accessible = await anyio.to_thread.run_sync(
            _fetch_file_with_access, file_id, caller_hash
        )
        if meta is None:
            raise HTTPException(status_code=404, detail=f"File {file_id!r} not found")
        if not accessible:
            raise HTTPException(
                status_code=403,
                detail="access denied: file is owned by another caller",
            )
        return meta

    @files_router.get("/{file_id}/content", summary="Stream raw file content")
    async def get_file_content(file_id: str, request: Request) -> Any:
        """Stream the raw bytes of the stored blob for *file_id*.

        Quarantined files are NOT served (404).
        """
        _reject_path_traversal(file_id)
        caller_hash = _require_auth(request)
        meta, accessible, blob_path = await anyio.to_thread.run_sync(
            _resolve_file_content, file_id, caller_hash
        )
        if meta is None:
            raise HTTPException(status_code=404, detail=f"File {file_id!r} not found")
        if not accessible:
            raise HTTPException(
                status_code=403,
                detail="access denied: file is owned by another caller",
            )
        if meta.status not in {"stored", "extracted", "indexed"} or (
            meta.scan_status == "quarantined"
        ):
            raise HTTPException(status_code=404, detail="File is not available")
        if blob_path is None:
            raise HTTPException(status_code=404, detail="Blob not found on disk")

        return FileResponse(
            path=str(blob_path),
            media_type=meta.media_type,
            filename=meta.name,
        )
