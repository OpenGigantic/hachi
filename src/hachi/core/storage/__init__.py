"""Atomic writes, file locks, undo checkpoints, migrations, and file storage.

Code outside this package imports only the names below. The modules inside are
private: ``_atomic_io`` writes files so a crash never leaves half of one,
``_file_lock`` serializes writers across processes, ``_checkpoints`` keeps the
copies that undo restores, ``_migrations`` upgrades SQLite schemas, and ``_files``
stores, scans, and extracts uploaded files.
"""

from typing import TYPE_CHECKING

from hachi.core._lazy_exports import lazy_exports

if TYPE_CHECKING:
    from hachi.core.storage._atomic_io import (
        ChecksumError,
        atomic_write_chunks,
        atomic_write_json,
        atomic_write_text,
        quarantine_corrupt_file,
    )
    from hachi.core.storage._checkpoints import CheckpointManager
    from hachi.core.storage._file_lock import file_lock
    from hachi.core.storage._file_scanner import (
        ClamAVCommandScanner,
        RejectAllScanner,
        ScannerConfigurationError,
        ScannerExecutionError,
        ScanStatus,
        resolve_scanner,
    )
    from hachi.core.storage._file_spool import FileTooLargeError
    from hachi.core.storage._files import (
        ContentExtractor,
        FileMeta,
        FileMetaStore,
        FilePipeline,
        LocalStorageProvider,
        NoOpScanner,
        ScanResult,
        StorageProvider,
        VirusScanHook,
        _build_extractor_chain,
        find_extractor,
    )
    from hachi.core.storage._migrations import apply_migrations
    from hachi.core.storage._retention import (
        MaintenancePolicy,
        MaintenanceReport,
        checkpoint_and_compact_sqlite,
        prune_dead_letter_jobs,
        prune_files_and_orphan_blobs,
        prune_old_sessions,
        prune_terminal_runs,
        run_storage_maintenance,
    )

_EXPORTS = {
    "ChecksumError": "_atomic_io",
    "atomic_write_chunks": "_atomic_io",
    "atomic_write_json": "_atomic_io",
    "atomic_write_text": "_atomic_io",
    "quarantine_corrupt_file": "_atomic_io",
    "CheckpointManager": "_checkpoints",
    "file_lock": "_file_lock",
    "ClamAVCommandScanner": "_file_scanner",
    "RejectAllScanner": "_file_scanner",
    "ScanStatus": "_file_scanner",
    "ScannerConfigurationError": "_file_scanner",
    "ScannerExecutionError": "_file_scanner",
    "resolve_scanner": "_file_scanner",
    "FileTooLargeError": "_file_spool",
    "ContentExtractor": "_files",
    "FileMeta": "_files",
    "FileMetaStore": "_files",
    "FilePipeline": "_files",
    "LocalStorageProvider": "_files",
    "NoOpScanner": "_files",
    "ScanResult": "_files",
    "StorageProvider": "_files",
    "VirusScanHook": "_files",
    "_build_extractor_chain": "_files",
    "find_extractor": "_files",
    "apply_migrations": "_migrations",
    "MaintenancePolicy": "_retention",
    "MaintenanceReport": "_retention",
    "checkpoint_and_compact_sqlite": "_retention",
    "prune_dead_letter_jobs": "_retention",
    "prune_files_and_orphan_blobs": "_retention",
    "prune_old_sessions": "_retention",
    "prune_terminal_runs": "_retention",
    "run_storage_maintenance": "_retention",
}

__all__ = [
    "CheckpointManager",
    "ChecksumError",
    "ClamAVCommandScanner",
    "ContentExtractor",
    "FileMeta",
    "FileMetaStore",
    "FilePipeline",
    "FileTooLargeError",
    "LocalStorageProvider",
    "MaintenancePolicy",
    "MaintenanceReport",
    "NoOpScanner",
    "RejectAllScanner",
    "ScanResult",
    "ScanStatus",
    "ScannerConfigurationError",
    "ScannerExecutionError",
    "StorageProvider",
    "VirusScanHook",
    "_build_extractor_chain",
    "apply_migrations",
    "atomic_write_chunks",
    "atomic_write_json",
    "atomic_write_text",
    "checkpoint_and_compact_sqlite",
    "file_lock",
    "find_extractor",
    "prune_dead_letter_jobs",
    "prune_files_and_orphan_blobs",
    "prune_old_sessions",
    "prune_terminal_runs",
    "quarantine_corrupt_file",
    "resolve_scanner",
    "run_storage_maintenance",
]

if not TYPE_CHECKING:
    __getattr__, __dir__ = lazy_exports(__name__, globals(), _EXPORTS)
