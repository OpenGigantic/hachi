"""Regression tests for per-caller file ownership isolation (BB-347)."""

from __future__ import annotations

import hashlib
import io
import threading
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any
from unittest.mock import patch

from fastapi.testclient import TestClient

from hachi.core.storage import FileMeta, FileMetaStore, FilePipeline, LocalStorageProvider
from hachi.gateway.control_plane import GatewayControlPlane
from hachi.gateway.fastapi_app import create_gateway_app

if TYPE_CHECKING:
    from pathlib import Path

_TOKEN_A = "token-file-owner-alpha"
_HASH_A = hashlib.sha256(_TOKEN_A.encode()).hexdigest()
_TOKEN_B = "token-file-owner-beta"
_HASH_B = hashlib.sha256(_TOKEN_B.encode()).hexdigest()
_HASH_C = hashlib.sha256(b"token-file-owner-gamma").hexdigest()


def _fake_paths(tmp_path: Path) -> SimpleNamespace:
    blobs_dir = tmp_path / "blobs"
    blobs_dir.mkdir(parents=True, exist_ok=True)
    return SimpleNamespace(files_db=tmp_path / "files.db", blobs_dir=blobs_dir)


def _make_pipeline(tmp_path: Path) -> tuple[FileMetaStore, FilePipeline]:
    paths = _fake_paths(tmp_path)
    store = FileMetaStore(paths.files_db)
    storage = LocalStorageProvider(paths.blobs_dir)
    pipeline = FilePipeline(meta_store=store, storage=storage)
    return store, pipeline


class TestFileOwnershipStore:
    """FileMetaStore and FilePipeline enforce per-caller ownership with dedup safety."""

    def test_owned_file_is_isolated_from_other_callers(self, tmp_path: Path) -> None:
        store, pipeline = _make_pipeline(tmp_path)
        meta = pipeline.ingest(
            name="secret.txt",
            media_type="text/plain",
            data=io.BytesIO(b"top secret"),
            owner_token_hash=_HASH_A,
        )

        assert store.is_accessible(meta.file_id, _HASH_A) is True
        assert store.is_accessible(meta.file_id, _HASH_B) is False
        assert store.is_accessible(meta.file_id, None) is True

        assert [m.file_id for m in store.list_all(owner_token_hash=_HASH_A)] == [meta.file_id]
        assert store.list_all(owner_token_hash=_HASH_B) == []

    def test_duplicate_content_upload_grants_both_uploaders_without_evicting_first(
        self, tmp_path: Path
    ) -> None:
        store, pipeline = _make_pipeline(tmp_path)
        payload = b"shared identical bytes"

        meta_a = pipeline.ingest(
            name="a.txt",
            media_type="text/plain",
            data=io.BytesIO(payload),
            owner_token_hash=_HASH_A,
        )
        meta_b = pipeline.ingest(
            name="b.txt",
            media_type="text/plain",
            data=io.BytesIO(payload),
            owner_token_hash=_HASH_B,
        )

        assert meta_a.file_id == meta_b.file_id
        assert store.is_accessible(meta_a.file_id, _HASH_A) is True
        assert store.is_accessible(meta_a.file_id, _HASH_B) is True
        assert store.is_accessible(meta_a.file_id, _HASH_C) is False

    def test_legacy_ownerless_file_remains_accessible_for_backward_compat(
        self, tmp_path: Path
    ) -> None:
        store, _ = _make_pipeline(tmp_path)
        legacy = FileMeta(
            file_id="f" * 64,
            name="legacy.txt",
            media_type="text/plain",
            size=5,
            status="stored",
        )
        store.save(legacy)

        assert store.is_accessible(legacy.file_id, _HASH_A) is True
        assert store.is_accessible(legacy.file_id, _HASH_B) is True
        assert [m.file_id for m in store.list_all(owner_token_hash=_HASH_A)] == [legacy.file_id]

    def test_single_connection_for_get_list_and_batched_attachments(self, tmp_path: Path) -> None:
        store, pipeline = _make_pipeline(tmp_path)
        ids_a = [
            pipeline.ingest(
                name=f"a{i}.txt",
                media_type="text/plain",
                data=io.BytesIO(f"payload-a-{i}".encode()),
                owner_token_hash=_HASH_A,
            ).file_id
            for i in range(3)
        ]
        ids_b = [
            pipeline.ingest(
                name=f"b{i}.txt",
                media_type="text/plain",
                data=io.BytesIO(f"payload-b-{i}".encode()),
                owner_token_hash=_HASH_B,
            ).file_id
            for i in range(2)
        ]

        connect_calls = 0
        orig_connect = store._connect

        def _counting_connect() -> Any:
            nonlocal connect_calls
            connect_calls += 1
            return orig_connect()

        with patch.object(store, "_connect", side_effect=_counting_connect):
            # Single-record metadata + ownership uses one connection.
            meta, allowed = store.get_with_access(ids_a[0], _HASH_A)
            assert meta is not None and allowed is True
            assert connect_calls == 1

            meta_denied, allowed_denied = store.get_with_access(ids_b[0], _HASH_A)
            assert meta_denied is not None and allowed_denied is False
            assert connect_calls == 2

            # List query filters in SQL with one connection.
            listed = store.list_all(owner_token_hash=_HASH_A)
            assert {m.file_id for m in listed} == set(ids_a)
            assert connect_calls == 3

            # Batched 5-attachment lookup uses one connection total.
            batched = store.get_accessible_many(ids_a + ids_b, _HASH_A)
            assert set(batched.keys()) == set(ids_a)
            assert connect_calls == 4

            # Empty batch opens zero connections.
            assert store.get_accessible_many([], _HASH_A) == {}
            assert connect_calls == 4


class TestFilesRoutesOwnership:
    """/files routes stamp ownership on upload and gate list, metadata, and content."""

    def test_upload_stamps_owner_and_blocks_other_caller_from_list_meta_and_content(
        self, tmp_path: Path
    ) -> None:
        paths = _fake_paths(tmp_path)
        cp = GatewayControlPlane()
        app_a = create_gateway_app(cp, auth_token=_TOKEN_A)
        app_b = create_gateway_app(cp, auth_token=_TOKEN_B)

        with patch("hachi.core.config._paths.get_hachi_paths", return_value=paths):
            with TestClient(app_a) as client_a:
                upload = client_a.post(
                    "/files",
                    files={"file": ("private.txt", b"caller-a-secret", "text/plain")},
                    headers={"Authorization": f"Bearer {_TOKEN_A}"},
                )
                assert upload.status_code == 200
                body = upload.json()
                file_id = body["file_id"]
                assert "owner_token_hash" not in body

                assert [
                    f["file_id"]
                    for f in client_a.get(
                        "/files", headers={"Authorization": f"Bearer {_TOKEN_A}"}
                    ).json()
                ] == [file_id]
                assert (
                    client_a.get(
                        f"/files/{file_id}", headers={"Authorization": f"Bearer {_TOKEN_A}"}
                    ).status_code
                    == 200
                )
                content_a = client_a.get(
                    f"/files/{file_id}/content",
                    headers={"Authorization": f"Bearer {_TOKEN_A}"},
                )
                assert content_a.status_code == 200
                assert content_a.content == b"caller-a-secret"

            with TestClient(app_b) as client_b:
                list_b = client_b.get("/files", headers={"Authorization": f"Bearer {_TOKEN_B}"})
                assert list_b.status_code == 200
                assert list_b.json() == []

                meta_b = client_b.get(
                    f"/files/{file_id}",
                    headers={"Authorization": f"Bearer {_TOKEN_B}"},
                )
                assert meta_b.status_code == 403

                content_b = client_b.get(
                    f"/files/{file_id}/content",
                    headers={"Authorization": f"Bearer {_TOKEN_B}"},
                )
                assert content_b.status_code == 403

    def test_session_message_attachment_ids_skip_files_owned_by_another_caller(
        self, tmp_path: Path
    ) -> None:
        paths = _fake_paths(tmp_path)
        store = FileMetaStore(paths.files_db)
        storage = LocalStorageProvider(paths.blobs_dir)
        pipeline = FilePipeline(meta_store=store, storage=storage)
        meta = pipeline.ingest(
            name="confidential.txt",
            media_type="text/plain",
            data=io.BytesIO(b"secret body"),
            owner_token_hash=_HASH_A,
        )
        sidecar = f"{meta.file_id}.txt"
        storage.put(sidecar, io.BytesIO(b"secret extracted text"))
        store.update_status(meta.file_id, "extracted", extracted_text_ref=sidecar)

        seen_prompts: list[str] = []
        cp = GatewayControlPlane(
            on_chat=lambda _sid, prompt, *, turn=None: (
                seen_prompts.append(prompt),
                f"echo:{prompt}",
            )[1],
        )
        app_b = create_gateway_app(cp, auth_token=_TOKEN_B)

        with patch("hachi.core.config._paths.get_hachi_paths", return_value=paths):
            with TestClient(app_b) as client_b:
                created = client_b.post(
                    "/sessions",
                    json={"client_id": "client-b", "surface": "test", "protocol_version": "1.0"},
                    headers={"Authorization": f"Bearer {_TOKEN_B}"},
                )
                assert created.status_code == 200
                sid = created.json()["session_id"]

                msg = client_b.post(
                    f"/sessions/{sid}/messages",
                    json={"prompt": "summarize attachment", "attachment_ids": [meta.file_id]},
                    headers={"Authorization": f"Bearer {_TOKEN_B}"},
                )
                assert msg.status_code == 200

        assert seen_prompts == ["summarize attachment"]

    def test_no_auth_mode_allows_reading_all_files(self, tmp_path: Path) -> None:
        paths = _fake_paths(tmp_path)
        store = FileMetaStore(paths.files_db)
        storage = LocalStorageProvider(paths.blobs_dir)
        pipeline = FilePipeline(meta_store=store, storage=storage)
        meta = pipeline.ingest(
            name="owned.txt",
            media_type="text/plain",
            data=io.BytesIO(b"owned bytes"),
            owner_token_hash=_HASH_A,
        )

        cp = GatewayControlPlane()
        app = create_gateway_app(cp, allow_unauthenticated=True)
        with (
            patch("hachi.core.config._paths.get_hachi_paths", return_value=paths),
            TestClient(app) as client,
        ):
            assert [f["file_id"] for f in client.get("/files").json()] == [meta.file_id]
            assert client.get(f"/files/{meta.file_id}").status_code == 200
            assert client.get(f"/files/{meta.file_id}/content").content == b"owned bytes"

    def test_file_routes_offload_sqlite_lookups_off_event_loop_with_single_query(
        self, tmp_path: Path
    ) -> None:
        import sqlite3

        from hachi.gateway.routes.sessions import _build_augmented_prompt

        paths = _fake_paths(tmp_path)
        store = FileMetaStore(paths.files_db)
        storage = LocalStorageProvider(paths.blobs_dir)
        pipeline = FilePipeline(meta_store=store, storage=storage)
        meta1 = pipeline.ingest(
            name="offload1.txt",
            media_type="text/plain",
            data=io.BytesIO(b"offload-data-1"),
            owner_token_hash=_HASH_A,
        )
        meta2 = pipeline.ingest(
            name="offload2.txt",
            media_type="text/plain",
            data=io.BytesIO(b"offload-data-2"),
            owner_token_hash=_HASH_A,
        )

        cp = GatewayControlPlane()
        app = create_gateway_app(cp, auth_token=_TOKEN_A)
        loop_threads: list[int] = []
        connect_threads: list[int] = []

        @app.middleware("http")
        async def _capture_loop_thread(request: Any, call_next: Any) -> Any:
            loop_threads.append(threading.get_ident())
            return await call_next(request)

        orig_sqlite_connect = sqlite3.connect

        def _tracking_sqlite_connect(*args: Any, **kwargs: Any) -> sqlite3.Connection:
            if args and str(args[0]) == str(paths.files_db):
                connect_threads.append(threading.get_ident())
            return orig_sqlite_connect(*args, **kwargs)

        with (
            patch("hachi.core.config._paths.get_hachi_paths", return_value=paths),
            patch(
                "hachi.core.storage._files.sqlite3.connect",
                side_effect=_tracking_sqlite_connect,
            ),
            TestClient(app) as client,
        ):
            headers = {"Authorization": f"Bearer {_TOKEN_A}"}
            assert client.get("/files", headers=headers).status_code == 200
            assert len(connect_threads) == 1
            assert connect_threads[-1] != loop_threads[-1]

            assert client.get(f"/files/{meta1.file_id}", headers=headers).status_code == 200
            assert len(connect_threads) == 2
            assert connect_threads[-1] != loop_threads[-1]

            assert client.get(f"/files/{meta1.file_id}/content", headers=headers).status_code == 200
            assert len(connect_threads) == 3
            assert connect_threads[-1] != loop_threads[-1]

            augmented = _build_augmented_prompt(
                "read these",
                [meta1.file_id, meta2.file_id],
                caller_hash=_HASH_A,
            )
            assert "offload1.txt" in augmented and "offload2.txt" in augmented
            assert len(connect_threads) == 4
