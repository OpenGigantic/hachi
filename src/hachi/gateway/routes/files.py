"""The ``/files`` routes: upload a file, list files, and read one's metadata or content."""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

import anyio
from fastapi import APIRouter, File, HTTPException, Query, UploadFile, params
from fastapi.responses import FileResponse

from hachi.core.runtime.job_handlers import extract_now
from hachi.core.storage import FileMeta, FileMetaStore, FilePipeline, resolve_media_type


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


def _get_file_pipeline() -> FilePipeline:
    """Build a FilePipeline from paths (one per request; lightweight)."""
    from hachi.core.config import get_hachi_paths
    from hachi.core.storage import LocalStorageProvider, NoOpScanner

    paths = get_hachi_paths()
    meta_store = FileMetaStore(paths.files_db)
    storage = LocalStorageProvider(paths.blobs_dir, _files_max_bytes())
    return FilePipeline(
        meta_store=meta_store,
        storage=storage,
        scanner=NoOpScanner(),
        allowed_types=_files_allowed_types(),
        max_size_bytes=_files_max_bytes(),
    )


def _get_file_meta_store() -> FileMetaStore:
    from hachi.core.config import get_hachi_paths

    return FileMetaStore(get_hachi_paths().files_db)


def _reject_path_traversal(file_id: str) -> None:
    """Raise 400 if *file_id* contains path traversal sequences."""
    if "/" in file_id or "\\" in file_id or ".." in file_id or not file_id:
        raise HTTPException(status_code=400, detail="Invalid file_id")


def build_files_router(protected_dependencies: Sequence[params.Depends]) -> APIRouter:
    """Build the files router from what create_gateway_app passes in."""
    # ------------------------------------------------------------------
    # File and attachment routes
    # POST   /files              multipart upload; returns FileMeta JSON
    # GET    /files              list all file metadata records
    # GET    /files/{id}         get FileMeta for a single file
    # GET    /files/{id}/content stream raw bytes (FileResponse)
    # ------------------------------------------------------------------
    files_router = APIRouter(prefix="/files", tags=["files"], dependencies=protected_dependencies)
    _add_upload_routes(files_router)
    _add_read_routes(files_router)
    return files_router


def _add_upload_routes(files_router: APIRouter) -> None:
    """Add the route that uploads a file."""

    @files_router.post("", summary="Upload a file attachment")
    async def upload_file(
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

        media_type = resolve_media_type(file.filename, claimed_type or file.content_type or "")

        # Fast-path size check when Starlette already knows the spooled upload size.
        max_bytes = _files_max_bytes()
        if file.size is not None and file.size > max_bytes:
            raise HTTPException(
                status_code=413,
                detail=f"File exceeds maximum allowed size ({max_bytes} bytes)",
            )

        from hachi.core.storage import FileTooLargeError

        try:
            await file.seek(0)
            pipeline = _get_file_pipeline()
            meta = pipeline.ingest(
                name=file.filename,
                media_type=media_type,
                data=file.file,
            )
        except FileTooLargeError as exc:
            raise HTTPException(status_code=413, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        finally:
            await file.close()

        # A long document takes seconds to read.
        return await anyio.to_thread.run_sync(extract_now, meta)


def _add_read_routes(files_router: APIRouter) -> None:
    """Add the routes that list files and read one's metadata or content."""

    @files_router.get("", summary="List all file attachments")
    async def list_files() -> list[FileMeta]:
        """Return all stored file metadata records, newest first."""
        store = _get_file_meta_store()
        return store.list_all()

    @files_router.get("/{file_id}", summary="Get file metadata")
    async def get_file_meta(file_id: str) -> FileMeta:
        """Return the :class:`FileMeta` record for a single *file_id*."""
        _reject_path_traversal(file_id)
        store = _get_file_meta_store()
        meta = store.get(file_id)
        if meta is None:
            raise HTTPException(status_code=404, detail=f"File {file_id!r} not found")
        return meta

    @files_router.get("/{file_id}/content", summary="Stream raw file content")
    async def get_file_content(file_id: str) -> Any:
        """Stream the raw bytes of the stored blob for *file_id*.

        Quarantined files are NOT served (404).
        """
        _reject_path_traversal(file_id)
        store = _get_file_meta_store()
        meta = store.get(file_id)
        if meta is None:
            raise HTTPException(status_code=404, detail=f"File {file_id!r} not found")
        if meta.status not in {"stored", "extracted", "indexed"}:
            raise HTTPException(status_code=404, detail="File is not available")

        from hachi.core.config import get_hachi_paths

        blobs_root = get_hachi_paths().blobs_dir.resolve()
        blob_path = blobs_root / file_id
        if (
            blob_path.is_symlink()
            or not blob_path.exists()
            or not blob_path.resolve().is_relative_to(blobs_root)
        ):
            raise HTTPException(status_code=404, detail="Blob not found on disk")

        return FileResponse(
            path=str(blob_path),
            media_type=meta.media_type,
            filename=meta.name,
        )
