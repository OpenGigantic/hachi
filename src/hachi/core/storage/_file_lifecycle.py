"""Recoverable metadata and blob lifecycle transitions for ``FilePipeline`` (BB-253).

Ensures that scan, storage, or metadata commit failures never leave stale
``received`` or ``validated`` rows without blobs, never leak orphaned blobs on
failed metadata commits, and never corrupt already-committed content-addressed
records on failed re-uploads.
"""

from __future__ import annotations

import contextlib
import logging
from dataclasses import dataclass
from typing import IO, TYPE_CHECKING

from hachi.core.storage._file_scanner import derive_scan_status

if TYPE_CHECKING:
    from hachi.core.storage._files import (
        FileMeta,
        FileMetaStore,
        StorageProvider,
        VirusScanHook,
    )

_logger = logging.getLogger(__name__)

COMMITTED_FILE_STATUSES: frozenset[str] = frozenset({"stored", "extracted", "indexed"})


@dataclass(frozen=True)
class IngestCandidate:
    """Validated file stream and identity ready for scan, storage, and commit."""

    file_id: str
    name: str
    base_type: str
    size: int
    stream: IO[bytes]
    owner_token_hash: str | None = None


def _record_failure(
    meta_store: FileMetaStore,
    candidate: IngestCandidate,
    *,
    had_committed_blob: bool,
) -> None:
    """Persist ``status='failed'`` unless a committed record already exists."""
    if had_committed_blob:
        return
    from hachi.core.storage._files import FileMeta

    with contextlib.suppress(Exception):
        meta_store.save(
            FileMeta(
                file_id=candidate.file_id,
                name=candidate.name,
                media_type=candidate.base_type,
                size=candidate.size,
                status="failed",
            ),
            owner_token_hash=candidate.owner_token_hash,
        )


def commit_ingested_file(
    meta_store: FileMetaStore,
    storage: StorageProvider,
    scanner: VirusScanHook,
    candidate: IngestCandidate,
) -> FileMeta:
    """Scan, store, and commit file metadata with failure rollback (BB-253)."""
    from hachi.core.storage._files import FileMeta

    prior = meta_store.get(candidate.file_id)
    had_committed_blob = prior is not None and prior.status in COMMITTED_FILE_STATUSES

    # 1. Virus / malware scan before writing any blob or committed metadata.
    try:
        candidate.stream.seek(0)
        result = scanner.scan(candidate.file_id, candidate.stream)
    except Exception:
        _record_failure(meta_store, candidate, had_committed_blob=had_committed_blob)
        raise

    scan_status = derive_scan_status(result)
    if not result.safe:
        quarantined = FileMeta(
            file_id=candidate.file_id,
            name=candidate.name,
            media_type=candidate.base_type,
            size=candidate.size,
            status="quarantined",
            scan_status="quarantined",
        )
        meta_store.save(quarantined, owner_token_hash=candidate.owner_token_hash)
        _logger.warning(
            "FilePipeline: quarantined %r: threat=%r scanner=%r",
            candidate.file_id,
            result.threat,
            result.scanner,
        )
        return quarantined

    # 2. Store blob atomically BEFORE committing 'stored' metadata.
    try:
        candidate.stream.seek(0)
        storage.put(candidate.file_id, candidate.stream)
    except Exception:
        _record_failure(meta_store, candidate, had_committed_blob=had_committed_blob)
        raise

    # 3. Commit 'stored' metadata; clean up any freshly written orphan on DB failure.
    stored = FileMeta(
        file_id=candidate.file_id,
        name=candidate.name,
        media_type=candidate.base_type,
        size=candidate.size,
        status="stored",
        scan_status=scan_status,
        extracted_text_ref=(
            prior.extracted_text_ref if had_committed_blob and prior is not None else None
        ),
    )
    try:
        meta_store.save(stored, owner_token_hash=candidate.owner_token_hash)
    except Exception:
        if not had_committed_blob:
            with contextlib.suppress(Exception):
                storage.delete(candidate.file_id)
        raise
    return stored
