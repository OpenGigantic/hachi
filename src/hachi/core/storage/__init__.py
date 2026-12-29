"""Atomic writes, file locks, undo checkpoints, migrations, and file storage.

Code outside this package imports only the names below. The modules inside are
private: ``_atomic_io`` writes files so a crash never leaves half of one,
``_file_lock`` serializes writers across processes, ``_live_marks`` shows them what a
running process holds, ``_checkpoints`` keeps the copies that undo restores,
``_migrations`` upgrades SQLite schemas, ``_damaged_databases`` finds a damaged one and
moves it aside, ``_full_text`` sets how SQLite searches text, ``_files`` stores and scans
uploaded files, and ``_file_text`` reads their text.
"""

from typing import TYPE_CHECKING

from hachi.core._lazy_exports import lazy_exports

if TYPE_CHECKING:
    from hachi.core.storage._atomic_io import (
        ChecksumError,
        atomic_write_chunks,
        atomic_write_json,
        atomic_write_text,
        deleting,
        quarantine_corrupt_file,
    )
    from hachi.core.storage._checkpoints import CheckpointManager
    from hachi.core.storage._damaged_databases import (
        is_damage,
        is_damaged_database,
        set_aside_database,
    )
    from hachi.core.storage._file_lock import NotWritableError, file_lock, lock_to_replace
    from hachi.core.storage._file_scanner import (
        ClamAVCommandScanner,
        RejectAllScanner,
        ScannerConfigurationError,
        ScannerExecutionError,
        ScanStatus,
        resolve_scanner,
    )
    from hachi.core.storage._file_spool import FileTooLargeError
    from hachi.core.storage._file_text import (
        DamagedFileError,
        MissingReaderError,
        UnreadableFileError,
        decode_text,
        describe_readable_files,
        extract_text,
        is_document,
        is_picture,
        read_lines,
        resolve_media_type,
    )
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
    from hachi.core.storage._full_text import (
        FTS_TOKENIZER,
        find_excerpt,
        match_any_word,
        read_words,
        split_unspaced,
        split_unspaced_words,
    )
    from hachi.core.storage._live_marks import LiveMarks
    from hachi.core.storage._migrations import apply_migrations
    from hachi.core.storage._retention import (
        MaintenancePolicy,
        MaintenanceReport,
        checkpoint_and_compact_sqlite,
        prune_dead_letter_jobs,
        prune_files_and_orphan_blobs,
        prune_terminal_runs,
    )
    from hachi.core.storage._word_forms import (
        find_words,
        has_same_words,
        holds_most,
        read_content,
        read_names,
    )

_EXPORTS = {
    "ChecksumError": "_atomic_io",
    "atomic_write_chunks": "_atomic_io",
    "atomic_write_json": "_atomic_io",
    "atomic_write_text": "_atomic_io",
    "deleting": "_atomic_io",
    "quarantine_corrupt_file": "_atomic_io",
    "CheckpointManager": "_checkpoints",
    "is_damage": "_damaged_databases",
    "is_damaged_database": "_damaged_databases",
    "set_aside_database": "_damaged_databases",
    "NotWritableError": "_file_lock",
    "file_lock": "_file_lock",
    "lock_to_replace": "_file_lock",
    "ClamAVCommandScanner": "_file_scanner",
    "RejectAllScanner": "_file_scanner",
    "ScanStatus": "_file_scanner",
    "ScannerConfigurationError": "_file_scanner",
    "ScannerExecutionError": "_file_scanner",
    "resolve_scanner": "_file_scanner",
    "FileTooLargeError": "_file_spool",
    "DamagedFileError": "_file_text",
    "UnreadableFileError": "_file_text",
    "decode_text": "_file_text",
    "describe_readable_files": "_file_text",
    "extract_text": "_file_text",
    "is_document": "_file_text",
    "MissingReaderError": "_file_text",
    "is_picture": "_file_text",
    "read_lines": "_file_text",
    "resolve_media_type": "_file_text",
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
    "FTS_TOKENIZER": "_full_text",
    "find_excerpt": "_full_text",
    "find_words": "_word_forms",
    "has_same_words": "_word_forms",
    "holds_most": "_word_forms",
    "read_content": "_word_forms",
    "read_names": "_word_forms",
    "match_any_word": "_full_text",
    "read_words": "_full_text",
    "split_unspaced": "_full_text",
    "split_unspaced_words": "_full_text",
    "LiveMarks": "_live_marks",
    "apply_migrations": "_migrations",
    "MaintenancePolicy": "_retention",
    "MaintenanceReport": "_retention",
    "checkpoint_and_compact_sqlite": "_retention",
    "prune_dead_letter_jobs": "_retention",
    "prune_files_and_orphan_blobs": "_retention",
    "prune_terminal_runs": "_retention",
}

__all__ = [
    "FTS_TOKENIZER",
    "CheckpointManager",
    "ChecksumError",
    "ClamAVCommandScanner",
    "ContentExtractor",
    "DamagedFileError",
    "FileMeta",
    "FileMetaStore",
    "FilePipeline",
    "FileTooLargeError",
    "LiveMarks",
    "LocalStorageProvider",
    "MaintenancePolicy",
    "MaintenanceReport",
    "MissingReaderError",
    "NoOpScanner",
    "NotWritableError",
    "RejectAllScanner",
    "ScanResult",
    "ScanStatus",
    "ScannerConfigurationError",
    "ScannerExecutionError",
    "StorageProvider",
    "UnreadableFileError",
    "VirusScanHook",
    "_build_extractor_chain",
    "apply_migrations",
    "atomic_write_chunks",
    "atomic_write_json",
    "atomic_write_text",
    "checkpoint_and_compact_sqlite",
    "decode_text",
    "deleting",
    "describe_readable_files",
    "extract_text",
    "file_lock",
    "find_excerpt",
    "find_extractor",
    "find_words",
    "has_same_words",
    "holds_most",
    "is_damage",
    "is_damaged_database",
    "is_document",
    "is_picture",
    "lock_to_replace",
    "match_any_word",
    "prune_dead_letter_jobs",
    "prune_files_and_orphan_blobs",
    "prune_terminal_runs",
    "quarantine_corrupt_file",
    "read_content",
    "read_lines",
    "read_names",
    "read_words",
    "resolve_media_type",
    "resolve_scanner",
    "set_aside_database",
    "split_unspaced",
    "split_unspaced_words",
]

if not TYPE_CHECKING:
    __getattr__, __dir__ = lazy_exports(__name__, globals(), _EXPORTS)
