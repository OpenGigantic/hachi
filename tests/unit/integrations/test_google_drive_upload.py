"""Drive uploads refuse symlinks that lead out of their folder."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

import pytest

from hachi.integrations.google.drive import DriveService

if TYPE_CHECKING:
    from pathlib import Path


class _UploadRecorder:
    """Stands in for the Google client and records each upload."""

    def __init__(self) -> None:
        self.uploads: list[str] = []

    def upload_multipart(self, endpoint: str, **kwargs: Any) -> dict[str, Any]:
        self.uploads.append(kwargs["file_path"])
        return {"id": "f1", "webViewLink": "https://drive/f1"}


def _link(link: Path, target: Path) -> Path:
    try:
        link.symlink_to(target)
    except OSError:
        pytest.skip("this OS account cannot create symlinks")
    return link


def _upload(path: Path) -> tuple[str, list[str]]:
    client = _UploadRecorder()
    result = DriveService(client=client).upload_file(str(path))  # type: ignore[arg-type]
    return result, client.uploads


def test_a_symlink_into_a_sibling_folder_with_the_same_prefix_is_refused(tmp_path: Path) -> None:
    """BB-192: the guard compared paths as strings, so `docs2` passed as inside `docs`."""
    (tmp_path / "docs").mkdir()
    (tmp_path / "docs2").mkdir()
    secret = tmp_path / "docs2" / "secret.txt"
    secret.write_text("private")
    link = _link(tmp_path / "docs" / "report.txt", secret)

    result, uploads = _upload(link)

    assert "points outside its declared directory" in result
    assert uploads == []


def test_a_symlink_to_another_folder_is_refused(tmp_path: Path) -> None:
    (tmp_path / "docs").mkdir()
    secret = tmp_path / "secret.txt"
    secret.write_text("private")
    link = _link(tmp_path / "docs" / "report.txt", secret)

    result, uploads = _upload(link)

    assert "Upload refused for security" in result
    assert uploads == []


def test_a_symlink_within_its_folder_uploads(tmp_path: Path) -> None:
    (tmp_path / "docs" / "sub").mkdir(parents=True)
    target = tmp_path / "docs" / "sub" / "report.txt"
    target.write_text("quarterly numbers")
    link = _link(tmp_path / "docs" / "report-link.txt", target)

    result, uploads = _upload(link)

    assert result == "File 'report-link.txt' uploaded successfully. ID: f1 [Link: https://drive/f1]"
    assert uploads == [str(link)]


def test_a_plain_file_uploads(tmp_path: Path) -> None:
    file = tmp_path / "notes.txt"
    file.write_text("hi")

    result, uploads = _upload(file)

    assert result.startswith("File 'notes.txt' uploaded successfully.")
    assert uploads == [str(file)]
