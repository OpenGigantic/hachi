"""Text extracted from an uploaded file is saved in a form the model can receive."""

from __future__ import annotations

import io
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from hachi.core.config import get_hachi_paths
from hachi.core.runtime.job_handlers import handle_auto_extract
from hachi.core.storage import FileMetaStore, FilePipeline, LocalStorageProvider, NoOpScanner


def test_a_pdf_with_a_lone_surrogate_is_extracted(
    isolated_hachi_home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """BB-1352: a PDF's own character map can name one, and the extraction failed."""
    page = SimpleNamespace(extract_text=lambda: "total \ud800 due")
    fake_pypdf = SimpleNamespace(PdfReader=lambda _data: SimpleNamespace(pages=[page]))
    monkeypatch.setitem(sys.modules, "pypdf", fake_pypdf)
    paths = get_hachi_paths()
    storage = LocalStorageProvider(paths.blobs_dir)
    pipeline = FilePipeline(
        meta_store=FileMetaStore(paths.files_db), storage=storage, scanner=NoOpScanner()
    )
    meta = pipeline.ingest("bill.pdf", "application/pdf", io.BytesIO(b"%PDF-1.4 not really"))

    payload = {"file_id": meta.file_id, "media_type": "application/pdf", "name": "bill.pdf"}
    assert handle_auto_extract(event_payload=payload) == f"extracted:{meta.file_id}"

    with storage.open(f"{meta.file_id}.txt") as saved:
        assert "total \ufffd due" in saved.read().decode("utf-8")
