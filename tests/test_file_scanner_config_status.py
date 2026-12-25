"""Regression tests for configurable file scanner policy and explicit scan status (BB-346)."""

from __future__ import annotations

import io
import sqlite3
import subprocess
import tracemalloc
from typing import IO, TYPE_CHECKING
from unittest.mock import MagicMock, patch

import pytest
from fastapi.testclient import TestClient

from hachi.core.config import get_hachi_paths
from hachi.core.errors import HachiError
from hachi.core.storage import (
    ClamAVCommandScanner,
    FileMetaStore,
    FilePipeline,
    LocalStorageProvider,
    NoOpScanner,
    RejectAllScanner,
    ScannerConfigurationError,
    ScannerExecutionError,
    ScanResult,
    resolve_scanner,
)
from hachi.gateway.control_plane import GatewayControlPlane
from hachi.gateway.fastapi_app import create_gateway_app

if TYPE_CHECKING:
    from pathlib import Path


class _CleanScanner:
    """Custom scanner simulating a real AV engine returning clean."""

    def scan(self, file_id: str, data: IO[bytes]) -> ScanResult:
        del file_id
        _ = data.read(16)
        data.seek(0)
        return ScanResult(safe=True, threat=None, scanner="TestAV")


class _ChunkRecordingStream:
    """Binary stream wrapper that records every requested read size."""

    def __init__(self, payload: bytes) -> None:
        self._buf = io.BytesIO(payload)
        self.read_sizes: list[int] = []

    def read(self, size: int = -1) -> bytes:
        self.read_sizes.append(size)
        return self._buf.read(size)

    def seek(self, offset: int, whence: int = 0) -> int:
        return self._buf.seek(offset, whence)


def _write_scan_hook_config(scan_hook: str) -> None:
    """Write ``[files] scan_hook`` into the active isolated ``settings.toml``."""
    cfg_path = get_hachi_paths().global_config_toml
    cfg_path.parent.mkdir(parents=True, exist_ok=True)
    cfg_path.write_text(f'[files]\nscan_hook = "{scan_hook}"\n', encoding="utf-8")


class TestScannerConfigAndStatus:
    """FileSettings.scan_hook resolves cleanly and FileMeta records explicit scan_status."""

    def test_noop_scanner_marks_file_meta_unscanned_and_persists_across_reload(
        self, tmp_path: Path
    ) -> None:
        store = FileMetaStore(tmp_path / "files.db")
        storage = LocalStorageProvider(tmp_path / "blobs")
        pipeline = FilePipeline(meta_store=store, storage=storage, scanner=NoOpScanner())

        meta = pipeline.ingest("notes.txt", "text/plain", io.BytesIO(b"hello world"))
        assert meta.status == "stored"
        assert meta.scan_status == "unscanned"

        reloaded = store.get(meta.file_id)
        assert reloaded is not None
        assert reloaded.scan_status == "unscanned"

    def test_real_scanner_marks_file_meta_clean(self, tmp_path: Path) -> None:
        store = FileMetaStore(tmp_path / "files.db")
        storage = LocalStorageProvider(tmp_path / "blobs")
        pipeline = FilePipeline(meta_store=store, storage=storage, scanner=_CleanScanner())

        meta = pipeline.ingest("clean.txt", "text/plain", io.BytesIO(b"clean bytes"))
        assert meta.status == "stored"
        assert meta.scan_status == "clean"
        reloaded = store.get(meta.file_id)
        assert reloaded is not None
        assert reloaded.scan_status == "clean"

    def test_reject_scanner_quarantines_and_marks_scan_status_quarantined(
        self, tmp_path: Path
    ) -> None:
        store = FileMetaStore(tmp_path / "files.db")
        storage = LocalStorageProvider(tmp_path / "blobs")
        pipeline = FilePipeline(
            meta_store=store,
            storage=storage,
            scanner=resolve_scanner("reject"),
        )

        assert isinstance(resolve_scanner("reject"), RejectAllScanner)
        meta = pipeline.ingest("blocked.txt", "text/plain", io.BytesIO(b"blocked"))
        assert meta.status == "quarantined"
        assert meta.scan_status == "quarantined"

    def test_unknown_or_missing_clamav_scan_hook_fails_closed(self) -> None:
        with pytest.raises(ScannerConfigurationError, match="Unknown"):
            resolve_scanner("custom-nonexistent-av")

        with (
            patch("hachi.core.storage._file_scanner.shutil.which", return_value=None),
            pytest.raises(ScannerConfigurationError, match="clamscan"),
        ):
            resolve_scanner("clamav")

    def test_clamav_command_scanner_maps_exit_codes_and_errors_to_hachi_errors(self) -> None:
        scanner = ClamAVCommandScanner(binary="/usr/bin/clamscan")
        captured_stdin: list[bytes] = []

        def _fake_run_clean(*_args: object, **kwargs: object) -> MagicMock:
            assert kwargs.get("shell") is False
            assert "input" not in kwargs
            stdin_obj = kwargs.get("stdin")
            assert hasattr(stdin_obj, "read")
            captured_stdin.append(stdin_obj.read())  # type: ignore[union-attr]
            return MagicMock(returncode=0, stdout=b"", stderr=b"")

        with patch(
            "hachi.core.storage._file_scanner.subprocess.run",
            side_effect=_fake_run_clean,
        ):
            clean = scanner.scan("f1", io.BytesIO(b"clean payload"))
            assert clean.safe is True
            assert clean.scanner == "ClamAVCommandScanner"
            assert captured_stdin == [b"clean payload"]

        with patch(
            "hachi.core.storage._file_scanner.subprocess.run",
            return_value=MagicMock(
                returncode=1, stdout=b"stream: Eicar-Signature FOUND", stderr=b""
            ),
        ):
            infected = scanner.scan("f2", io.BytesIO(b"eicar"))
            assert infected.safe is False
            assert infected.threat is not None and "Eicar-Signature" in infected.threat

        with (
            patch(
                "hachi.core.storage._file_scanner.subprocess.run",
                return_value=MagicMock(returncode=2, stdout=b"", stderr=b"engine error"),
            ),
            pytest.raises(ScannerExecutionError, match="clamscan failed") as exc_info,
        ):
            scanner.scan("f3", io.BytesIO(b"err"))
        assert isinstance(exc_info.value, HachiError)
        assert exc_info.value.http_status == 503

        with (
            patch(
                "hachi.core.storage._file_scanner.subprocess.run",
                side_effect=subprocess.TimeoutExpired(cmd=["clamscan"], timeout=1.0),
            ),
            pytest.raises(ScannerExecutionError, match="timed out") as timeout_info,
        ):
            scanner.scan("f4", io.BytesIO(b"slow"))
        assert isinstance(timeout_info.value, HachiError)
        assert timeout_info.value.http_status == 503

        with (
            patch(
                "hachi.core.storage._file_scanner.subprocess.run",
                side_effect=OSError("exec format error"),
            ),
            pytest.raises(ScannerExecutionError, match="could not be executed") as os_info,
        ):
            scanner.scan("f5", io.BytesIO(b"oserr"))
        assert isinstance(os_info.value, HachiError)

    def test_clamav_command_scanner_streams_large_payload_with_bounded_memory(self) -> None:
        scanner = ClamAVCommandScanner(binary="/usr/bin/clamscan")
        payload_size = 4 * 1024 * 1024
        stream = _ChunkRecordingStream(b"x" * payload_size)
        seen_size = 0

        def _fake_run(*_args: object, **kwargs: object) -> MagicMock:
            nonlocal seen_size
            stdin_obj = kwargs["stdin"]
            while chunk := stdin_obj.read(65536):
                seen_size += len(chunk)
            return MagicMock(returncode=0, stdout=b"", stderr=b"")

        tracemalloc.start()
        try:
            with patch(
                "hachi.core.storage._file_scanner.subprocess.run",
                side_effect=_fake_run,
            ):
                result = scanner.scan("big", stream)  # type: ignore[arg-type]
            _current, peak = tracemalloc.get_traced_memory()
        finally:
            tracemalloc.stop()

        assert result.safe is True
        assert seen_size == payload_size
        assert stream.read_sizes
        assert all(0 < size <= 65536 for size in stream.read_sizes)
        assert peak < 1 * 1024 * 1024

    def test_legacy_files_table_migrates_scan_status_default_unscanned(
        self, tmp_path: Path
    ) -> None:
        db_path = tmp_path / "files.db"
        conn = sqlite3.connect(str(db_path))
        conn.execute(
            """
            CREATE TABLE files (
                file_id TEXT PRIMARY KEY,
                name TEXT NOT NULL,
                media_type TEXT NOT NULL,
                size INTEGER NOT NULL,
                status TEXT NOT NULL DEFAULT 'received',
                created_at TEXT NOT NULL,
                extracted_text_ref TEXT
            )
            """
        )
        conn.execute(
            "INSERT INTO files VALUES (?, ?, ?, ?, ?, ?, ?)",
            ("a" * 64, "old.txt", "text/plain", 4, "stored", "2026-01-01T00:00:00+00:00", None),
        )
        conn.commit()
        conn.close()

        store = FileMetaStore(db_path)
        migrated = store.get("a" * 64)
        assert migrated is not None
        assert migrated.scan_status == "unscanned"


class TestFilesRouteScannerPolicy:
    """POST /files honors FileSettings.scan_hook from config and guards quarantined files."""

    def test_upload_honors_config_scan_hook_and_quarantines_fresh_and_prior_uploads(
        self, isolated_hachi_home: Path
    ) -> None:
        del isolated_hachi_home
        app = create_gateway_app(GatewayControlPlane(), auth_token="scan-tok")
        headers = {"Authorization": "Bearer scan-tok"}

        with TestClient(app) as client:
            # 1. Default/noop config marks upload unscanned and serves content.
            _write_scan_hook_config("noop")
            resp = client.post(
                "/files",
                files={"file": ("hello.txt", b"hello world", "text/plain")},
                headers=headers,
            )
            assert resp.status_code == 200
            stored_id = resp.json()["file_id"]
            assert resp.json()["scan_status"] == "unscanned"

            meta_resp = client.get(f"/files/{stored_id}", headers=headers)
            assert meta_resp.status_code == 200
            assert meta_resp.json()["scan_status"] == "unscanned"

            content_resp = client.get(f"/files/{stored_id}/content", headers=headers)
            assert content_resp.status_code == 200
            assert content_resp.content == b"hello world"

            # 2. Reject policy on a fresh upload keeps stored row quarantined and blocks content.
            _write_scan_hook_config("reject")
            fresh_resp = client.post(
                "/files",
                files={"file": ("blocked.txt", b"fresh blocked", "text/plain")},
                headers=headers,
            )
            assert fresh_resp.status_code == 200
            fresh_id = fresh_resp.json()["file_id"]
            assert fresh_resp.json()["status"] == "quarantined"
            assert fresh_resp.json()["scan_status"] == "quarantined"

            fresh_meta = client.get(f"/files/{fresh_id}", headers=headers)
            assert fresh_meta.status_code == 200
            assert fresh_meta.json()["status"] == "quarantined"
            assert fresh_meta.json()["scan_status"] == "quarantined"

            fresh_content = client.get(f"/files/{fresh_id}/content", headers=headers)
            assert fresh_content.status_code == 404

            # 3. Reject policy on previously stored bytes keeps stored row quarantined and 404s.
            reupload_resp = client.post(
                "/files",
                files={"file": ("hello.txt", b"hello world", "text/plain")},
                headers=headers,
            )
            assert reupload_resp.status_code == 200
            assert reupload_resp.json()["file_id"] == stored_id
            assert reupload_resp.json()["status"] == "quarantined"
            assert reupload_resp.json()["scan_status"] == "quarantined"

            reupload_meta = client.get(f"/files/{stored_id}", headers=headers)
            assert reupload_meta.status_code == 200
            assert reupload_meta.json()["status"] == "quarantined"
            assert reupload_meta.json()["scan_status"] == "quarantined"

            reupload_content = client.get(f"/files/{stored_id}/content", headers=headers)
            assert reupload_content.status_code == 404

            # 4. Unknown scanner hook fails closed with HTTP 503.
            _write_scan_hook_config("broken-av")
            bad_resp = client.post(
                "/files",
                files={"file": ("fail.txt", b"fail", "text/plain")},
                headers=headers,
            )
            assert bad_resp.status_code == 503

    def test_upload_returns_503_when_clamav_times_out_or_fails(
        self, isolated_hachi_home: Path
    ) -> None:
        del isolated_hachi_home
        _write_scan_hook_config("clamav")
        app = create_gateway_app(GatewayControlPlane(), auth_token="scan-tok")
        headers = {"Authorization": "Bearer scan-tok"}

        with (
            patch(
                "hachi.core.storage._file_scanner.shutil.which", return_value="/usr/bin/clamscan"
            ),
            TestClient(app) as client,
        ):
            with patch(
                "hachi.core.storage._file_scanner.subprocess.run",
                side_effect=subprocess.TimeoutExpired(cmd=["clamscan"], timeout=60.0),
            ):
                timeout_resp = client.post(
                    "/files",
                    files={"file": ("slow.txt", b"slow", "text/plain")},
                    headers=headers,
                )
                assert timeout_resp.status_code == 503

            with patch(
                "hachi.core.storage._file_scanner.subprocess.run",
                return_value=MagicMock(returncode=2, stdout=b"", stderr=b"db corrupt"),
            ):
                err_resp = client.post(
                    "/files",
                    files={"file": ("err.txt", b"err", "text/plain")},
                    headers=headers,
                )
                assert err_resp.status_code == 503
