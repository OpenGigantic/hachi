"""Core store for the file and attachment platform.

Implements:
- ``FileMeta``: Pydantic model for file metadata.
- ``StorageProvider``: Protocol: streaming put/open/delete.
- ``LocalStorageProvider``: Bytes under ``paths.blobs_dir``, atomic os.replace.
- ``ContentExtractor``: Protocol: bytes → extracted text, per media type.
- ``TextExtractor``: Zero-dep extractor for text/plain, text/csv, JSON, code.
- ``VirusScanHook``: Protocol: scan before storage.
- ``NoOpScanner``: Default allow-all scanner.
- ``ScanResult``: Scan outcome dataclass.
- ``FileMetaStore``: SQLite ``files`` table via ``apply_migrations``.
- ``FilePipeline``: Orchestrates Validate → Scan → Store → emit file.uploaded.
"""

from __future__ import annotations

import contextlib
import logging
import os
import sqlite3
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import IO, Any, Literal, Protocol

from pydantic import BaseModel, ConfigDict, Field

from hachi.core.events import FILE_UPLOADED, RuntimeEvent, now_iso
from hachi.core.storage import _file_ownership
from hachi.core.storage._file_lifecycle import IngestCandidate, commit_ingested_file
from hachi.core.storage._file_lock import file_lock
from hachi.core.storage._file_scanner import ScanStatus
from hachi.core.storage._file_spool import spool_and_hash

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Size / type constants
# ---------------------------------------------------------------------------

# Hard upload ceiling, default 50 MB.  Overridden by FileSettings.max_size_bytes.
_DEFAULT_MAX_SIZE_BYTES: int = 50 * 1024 * 1024

# Media types that are trivially extractable by the zero-dep text extractor.
_TEXT_MEDIA_TYPES: frozenset[str] = frozenset(
    {
        "text/plain",
        "text/csv",
        "text/html",
        "text/markdown",
        "text/x-python",
        "text/x-javascript",
        "text/x-typescript",
        "text/x-java-source",
        "text/x-c",
        "text/x-c++",
        "text/x-ruby",
        "text/x-go",
        "text/x-rust",
        "text/x-shellscript",
        "application/json",
        "application/x-yaml",
        "application/yaml",
        "application/toml",
        "application/x-toml",
    }
)

# ---------------------------------------------------------------------------
# FileMeta
# ---------------------------------------------------------------------------

FileStatus = Literal[
    "received", "validated", "stored", "extracted", "indexed", "quarantined", "failed"
]


class FileMeta(BaseModel):
    """Metadata record for a managed file attachment.

    ``file_id`` is the SHA-256 hex-digest of the raw file bytes, so identical
    content deduplicates automatically.
    """

    model_config = ConfigDict(extra="ignore")

    file_id: str = Field(description="SHA-256 hex-digest of the raw bytes.")
    name: str = Field(description="Original filename supplied by the caller.")
    media_type: str = Field(description="MIME type (e.g. 'text/plain', 'application/pdf').")
    size: int = Field(description="File size in bytes.")
    status: FileStatus = Field(default="received")
    scan_status: ScanStatus = Field(default="unscanned")
    created_at: str = Field(default_factory=now_iso)
    extracted_text_ref: str | None = Field(
        default=None,
        description="Path to the extracted-text sidecar, relative to blobs_dir.",
    )
    problem: str | None = Field(
        default=None, description="Why Hachi can't read the file's text, and what to do about it."
    )


# ---------------------------------------------------------------------------
# ScanResult
# ---------------------------------------------------------------------------


@dataclass
class ScanResult:
    """Outcome of a virus/malware scan."""

    safe: bool
    threat: str | None = None
    scanner: str = "NoOpScanner"


# ---------------------------------------------------------------------------
# Protocol definitions
# ---------------------------------------------------------------------------


class StorageProvider(Protocol):
    """Where raw bytes live.  Implementations must be streaming-safe."""

    def put(self, file_id: str, data: IO[bytes]) -> None:
        """Write *data* stream under *file_id*.  Atomic where possible."""
        ...

    def open(self, file_id: str) -> IO[bytes]:
        """Return an open binary stream for *file_id*."""
        ...

    def delete(self, file_id: str) -> None:
        """Remove *file_id* from the store.  No-op if not present."""
        ...


class ContentExtractor(Protocol):
    """Convert binary file content to plain text."""

    def supports(self, media_type: str) -> bool:
        """Return True when this extractor handles *media_type*."""
        ...

    def extract(self, data: IO[bytes], media_type: str) -> str:
        """Read from *data* and return extracted plain text."""
        ...


class VirusScanHook(Protocol):
    """Security hook invoked before a file is stored."""

    def scan(self, file_id: str, data: IO[bytes]) -> ScanResult:
        """Scan *data* for threats; rewind the stream before returning."""
        ...


# ---------------------------------------------------------------------------
# LocalStorageProvider
# ---------------------------------------------------------------------------

_CHUNK = 64 * 1024  # 64 KB streaming chunk


class LocalStorageProvider:
    """Disk-backed blob store under ``blobs_dir``.

    Writes use the atomic temp-file + ``os.replace`` technique from
    :class:`~hachi.core.storage.CheckpointManager` so a crash mid-write
    never leaves a corrupt partial file.
    """

    def __init__(self, blobs_dir: Path, max_size_bytes: int = _DEFAULT_MAX_SIZE_BYTES) -> None:
        """Create the blob folder if needed.

        Args:
            blobs_dir:      Root directory for raw blobs.
            max_size_bytes: Hard cap on any single file (enforced in ``put``).
        """
        self._dir = blobs_dir
        self._max_size = max_size_bytes
        self._dir.mkdir(parents=True, exist_ok=True)

    def _blob_path(self, file_id: str) -> Path:
        """Resolve the on-disk path for *file_id*, rejecting traversal and symlinks."""
        # Strip any directory separators: file_id must be a flat identifier, never "." or "..".
        safe = Path(file_id).name
        if safe != file_id or not safe or safe in {".", ".."}:
            raise ValueError(f"Invalid file_id (path traversal rejected): {file_id!r}")
        root = self._dir.resolve()
        candidate = root / safe
        if candidate.is_symlink() or not candidate.resolve().is_relative_to(root):
            raise ValueError(f"Invalid file_id (symlink or escape rejected): {file_id!r}")
        return candidate

    def put(self, file_id: str, data: IO[bytes]) -> None:
        """Stream *data* to disk under *file_id*, atomically.

        Raises:
            ValueError: If *file_id* contains path-traversal sequences.
            OSError:    If the write fails.
        """
        dest = self._blob_path(file_id)
        self._dir.mkdir(parents=True, exist_ok=True)
        tmp_path: Path | None = None
        try:
            with tempfile.NamedTemporaryFile(
                dir=self._dir, prefix=".tmp_", delete=False, suffix=".part"
            ) as tmp:
                tmp_path = Path(tmp.name)
                written = 0
                while True:
                    chunk = data.read(_CHUNK)
                    if not chunk:
                        break
                    if written + len(chunk) > self._max_size:
                        raise ValueError(
                            f"File exceeds maximum allowed size ({self._max_size} bytes)"
                        )
                    tmp.write(chunk)
                    written += len(chunk)
            os.replace(tmp_path, dest)
        except BaseException:
            if tmp_path is not None:
                tmp_path.unlink(missing_ok=True)
            raise
        logger.debug("LocalStorageProvider.put: %s (%d bytes)", file_id, written)

    def open(self, file_id: str) -> IO[bytes]:
        """Open *file_id* for streaming read.

        Raises:
            FileNotFoundError: If the blob does not exist.
            ValueError:        If *file_id* contains path-traversal sequences.
        """
        path = self._blob_path(file_id)
        return path.open("rb")

    def delete(self, file_id: str) -> None:
        """Remove *file_id*.  No-op if not present."""
        try:
            self._blob_path(file_id).unlink()
        except FileNotFoundError:
            pass


# ---------------------------------------------------------------------------
# NoOpScanner
# ---------------------------------------------------------------------------


class NoOpScanner:
    """Default virus scanner that allows all files (interface only).

    A real ClamAV / cloud scanner is a drop-in replacement.
    """

    def scan(self, file_id: str, data: IO[bytes]) -> ScanResult:
        """Always return safe.  Stream position is NOT changed."""
        return ScanResult(safe=True, threat=None, scanner="NoOpScanner")


# ---------------------------------------------------------------------------
# TextExtractor (zero-dep)
# ---------------------------------------------------------------------------


class TextExtractor:
    """Zero-dependency content extractor for plain-text and JSON files.

    Supports: text/plain, text/csv, text/html, text/markdown, code files,
    application/json, application/x-yaml, application/toml, etc.
    """

    def supports(self, media_type: str) -> bool:
        """Return True for all media types handled without optional deps."""
        base = media_type.split(";")[0].strip().lower()
        return base in _TEXT_MEDIA_TYPES

    def extract(self, data: IO[bytes], media_type: str) -> str:
        """Decode bytes as UTF-8 (replacing errors) and return the text."""
        raw = data.read()
        return raw.decode("utf-8", errors="replace")


# ---------------------------------------------------------------------------
# Optional extractors (pypdf, python-docx, openpyxl)
# ---------------------------------------------------------------------------


def _build_extractor_chain() -> list[ContentExtractor]:
    """Build the extractor chain, registering optional deps when installed.

    Hard imports MUST NOT appear at module top; this function is only called
    at runtime, so a missing extra just omits the extractor gracefully.
    """
    chain: list[ContentExtractor] = [TextExtractor()]

    # --- pypdf (PDF) ---
    try:
        import pypdf  # noqa: PLC0415

        class _PdfExtractor:
            def supports(self, media_type: str) -> bool:
                return media_type.split(";")[0].strip().lower() == "application/pdf"

            def extract(self, data: IO[bytes], media_type: str) -> str:
                reader = pypdf.PdfReader(data)
                parts = []
                for page in reader.pages:
                    parts.append(page.extract_text() or "")
                return "\n".join(parts)

        chain.append(_PdfExtractor())
        logger.debug("FilePlatform: pypdf extractor registered")
    except ImportError:
        logger.debug("FilePlatform: pypdf not installed; PDF extraction unavailable")

    # --- python-docx (DOCX) ---
    try:
        import docx  # noqa: PLC0415

        from hachi.core.storage._file_text import read_word_text

        class _DocxExtractor:
            def supports(self, media_type: str) -> bool:
                base = media_type.split(";")[0].strip().lower()
                return base in {
                    "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
                    "application/msword",
                }

            def extract(self, data: IO[bytes], media_type: str) -> str:
                doc = docx.Document(data)
                return read_word_text(doc)

        chain.append(_DocxExtractor())
        logger.debug("FilePlatform: python-docx extractor registered")
    except ImportError:
        logger.debug("FilePlatform: python-docx not installed; DOCX extraction unavailable")

    # --- openpyxl (XLSX) ---
    try:
        import openpyxl  # noqa: PLC0415

        from hachi.core.storage._file_text import write_cell

        class _XlsxExtractor:
            def supports(self, media_type: str) -> bool:
                base = media_type.split(";")[0].strip().lower()
                return base in {
                    "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                    "application/vnd.ms-excel",
                }

            def extract(self, data: IO[bytes], media_type: str) -> str:
                wb = openpyxl.load_workbook(data, read_only=True, data_only=True)
                lines = []
                for ws in wb.worksheets:
                    lines.append(f"# Sheet: {ws.title}")
                    for row in ws.iter_rows(values_only=True):
                        lines.append("\t".join(write_cell(value) for value in row))
                return "\n".join(lines)

        chain.append(_XlsxExtractor())
        logger.debug("FilePlatform: openpyxl extractor registered")
    except ImportError:
        logger.debug("FilePlatform: openpyxl not installed; XLSX extraction unavailable")

    return chain


def find_extractor(chain: list[ContentExtractor], media_type: str) -> ContentExtractor | None:
    """Return the first extractor in *chain* that supports *media_type*."""
    base = media_type.split(";")[0].strip().lower()
    for ext in chain:
        if ext.supports(base):
            return ext
    return None


# ---------------------------------------------------------------------------
# FileMetaStore (SQLite)
# ---------------------------------------------------------------------------

_FILES_SCHEMA = """
CREATE TABLE IF NOT EXISTS files (
    file_id            TEXT PRIMARY KEY,
    name               TEXT NOT NULL,
    media_type         TEXT NOT NULL,
    size               INTEGER NOT NULL,
    status             TEXT NOT NULL DEFAULT 'received',
    scan_status        TEXT NOT NULL DEFAULT 'unscanned',
    created_at         TEXT NOT NULL,
    extracted_text_ref TEXT
)
"""

_FILES_MIGRATIONS: list[tuple[str, str]] = [
    ("scan_status", "TEXT NOT NULL DEFAULT 'unscanned'"),
    ("problem", "TEXT"),
]


class FileMetaStore:
    """SQLite-backed metadata store for the file attachment platform.

    Uses the shared :func:`~hachi.core.storage.apply_migrations` helper so
    both fresh installs and upgrades receive the ``files`` table without an
    explicit migration version counter.
    """

    def __init__(self, db_path: Path, *, defer_init: bool = False) -> None:
        """Open the store, creating the database and its table if needed.

        Args:
            db_path: Path to the SQLite database file. Created if absent.
            defer_init: When ``True``, initialize the schema on the first query
                connection so one-shot lookups open only one SQLite connection.
        """
        db_path.parent.mkdir(parents=True, exist_ok=True)
        self._db_path = db_path
        self._schema_ready = False
        if not defer_init:
            with contextlib.closing(self._connect()):
                pass

    def _connect(self) -> sqlite3.Connection:
        # Another process may be creating the database now (BB-1428).
        with file_lock(self._db_path):
            conn = sqlite3.connect(str(self._db_path), timeout=10.0)
            conn.row_factory = sqlite3.Row
            conn.execute("PRAGMA journal_mode=WAL")
            conn.execute("PRAGMA synchronous=NORMAL")
            conn.execute("PRAGMA busy_timeout=5000")
            if not self._schema_ready:
                _file_ownership.ensure_files_schema(conn, _FILES_SCHEMA, _FILES_MIGRATIONS)
                self._schema_ready = True
        return conn

    def save(self, meta: FileMeta, *, owner_token_hash: str | None = None) -> None:
        """Insert or replace *meta* in the ``files`` table and optionally record its owner."""
        _file_ownership.save_meta_and_owner(self._connect(), meta, owner_token_hash)

    def is_accessible(self, file_id: str, caller_hash: str | None) -> bool:
        """Return True when *caller_hash* may access *file_id*."""
        return _file_ownership.is_file_accessible(self._connect(), file_id, caller_hash)

    def get_with_access(
        self, file_id: str, caller_hash: str | None
    ) -> tuple[FileMeta | None, bool]:
        """Fetch *file_id* metadata and caller accessibility in one SQLite query."""
        return _file_ownership.get_meta_with_access(self._connect(), file_id, caller_hash)

    def get_accessible_many(
        self, file_ids: list[str], caller_hash: str | None
    ) -> dict[str, FileMeta]:
        """Batch-fetch accessible metadata for *file_ids* in one query."""
        return _file_ownership.get_accessible_metas(self._connect, file_ids, caller_hash)

    def get(self, file_id: str) -> FileMeta | None:
        """Return the :class:`FileMeta` for *file_id*, or ``None``."""
        return self.get_with_access(file_id, None)[0]

    def list_all(self, *, owner_token_hash: str | None = None) -> list[FileMeta]:
        """Return stored file records visible to *owner_token_hash*, newest first."""
        return _file_ownership.list_accessible_metas(self._connect(), owner_token_hash)

    def update_status(
        self,
        file_id: str,
        status: FileStatus,
        extracted_text_ref: str | None = None,
        problem: str | None = None,
    ) -> None:
        """Update *status* and *problem* (and optionally *extracted_text_ref*) for *file_id*."""
        with contextlib.closing(self._connect()) as conn, conn:
            conn.execute(
                """
                UPDATE files
                SET status = ?, extracted_text_ref = COALESCE(?, extracted_text_ref), problem = ?
                WHERE file_id = ?
                """,
                (status, extracted_text_ref, problem, file_id),
            )


# ---------------------------------------------------------------------------
# FilePipeline
# ---------------------------------------------------------------------------


class FilePipeline:
    """Orchestrates the file ingest pipeline.

    Stages (inline): Validate → VirusScanHook → StorageProvider.put → FileMeta(stored)
                     → emit ``file.uploaded``.

    Heavy stages (extract, index) are dispatched as durable :class:`~hachi.jobs.Job`
    handlers via the ``JobRegistry`` reactive subscription on ``file.uploaded``.

    Args:
        meta_store:    Where FileMeta records are persisted.
        storage:       Where raw bytes live.
        scanner:       Virus/malware scan hook (default: :class:`NoOpScanner`).
        event_bus:     Optional :class:`~hachi.core.events.EventBus` for reactive
                       ``file.uploaded`` dispatch.  When ``None``, reactive extraction
                       is skipped.
        allowed_types: Set of allowed MIME base types.  Empty = allow all.
        max_size_bytes: Hard size cap.  Default 50 MB.
    """

    def __init__(
        self,
        meta_store: FileMetaStore,
        storage: StorageProvider,
        *,
        scanner: VirusScanHook | None = None,
        event_bus: Any = None,
        allowed_types: set[str] | None = None,
        max_size_bytes: int = _DEFAULT_MAX_SIZE_BYTES,
    ) -> None:
        self._meta = meta_store
        self._storage = storage
        self._scanner = scanner or NoOpScanner()
        self._bus = event_bus
        self._allowed_types = allowed_types or set()
        self._max_size = max_size_bytes

    # ------------------------------------------------------------------
    # Public
    # ------------------------------------------------------------------

    def ingest(
        self,
        name: str,
        media_type: str,
        data: IO[bytes],
        *,
        owner_token_hash: str | None = None,
    ) -> FileMeta:
        """Ingest a file through the pipeline and return its :class:`FileMeta`.

        Status transitions: received → validated → stored (inline).
        Extract/index transitions (extracted / indexed) happen reactively via
        the ``file.uploaded`` event → JobRegistry handler.

        Args:
            name:       Original filename.
            media_type: MIME type string (e.g. ``'text/plain'``).
            data:       Binary stream.  Need not be seekable; consumed once.
            owner_token_hash: Optional sha256 digest of the uploading caller's
                        bearer token for per-caller access isolation (BB-347).

        Returns:
            The persisted :class:`FileMeta` at ``stored`` status.

        Raises:
            ValueError: Oversized file, disallowed media type, or path traversal
                        detected in the file_id.
        """
        base_type = media_type.split(";")[0].strip().lower()

        # 1. Type validation (before storage).
        if self._allowed_types and base_type not in self._allowed_types:
            raise ValueError(
                f"Media type not allowed: {base_type!r}. Allowed: {sorted(self._allowed_types)}"
            )

        # 2. Bounded streaming hash + size check (never copies full payload into RAM).
        with spool_and_hash(data, max_size_bytes=self._max_size) as (file_id, size, stream):
            # 3-5. Scan, store atomically, and commit metadata with rollback on failure.
            candidate = IngestCandidate(
                file_id=file_id,
                name=name,
                base_type=base_type,
                size=size,
                stream=stream,
                owner_token_hash=owner_token_hash,
            )
            meta = commit_ingested_file(self._meta, self._storage, self._scanner, candidate)
            if meta.status == "quarantined":
                return meta

        # 6. Emit file.uploaded (triggers reactive extraction via JobRegistry).
        if self._bus is not None:
            event = RuntimeEvent(
                name=FILE_UPLOADED,
                payload={
                    "file_id": file_id,
                    "name": name,
                    "media_type": base_type,
                    "size": size,
                },
                timestamp=now_iso(),
            )
            try:
                self._bus.publish(event)
            except Exception:
                logger.exception("FilePipeline: event bus publish failed for %r", file_id)

        logger.info(
            "FilePipeline.ingest: %r stored (file_id=%r size=%d media_type=%r)",
            name,
            file_id,
            size,
            base_type,
        )
        return meta
