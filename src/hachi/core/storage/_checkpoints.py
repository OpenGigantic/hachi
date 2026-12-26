"""File checkpoints / rollback: an undo buffer for agent file mutations.

Before the agent overwrites (or creates) a file, the current state is snapshotted
here. ``rollback`` restores the most recent snapshot, so a non-technical user can
safely undo a mistaken edit. Snapshots are disk-backed so undo survives a
restart within the workspace.

Design: each ``snapshot`` records whether the target existed and (if so) a copy
of its bytes. ``rollback`` pops the latest matching record and restores it
(re-writing the old bytes, or deleting a file that didn't exist before).

All conversations share one list, so each record names the one that made the change.
A conversation takes back only its own changes, and none that has a newer one of the
same file on top. A record also has what the change left in the file, so an undo doesn't
lose what a person or another program did afterward. A file lock guards the list, because
several chats and processes change it at the same time.
"""

from __future__ import annotations

import hashlib
import json
import os
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from hachi.core.errors import HachiError
from hachi.core.storage._atomic_io import atomic_write_json
from hachi.core.storage._file_lock import file_lock
from hachi.core.storage._user_file_lock import hold_files


class NoChangeError(HachiError):
    """An undo has nothing that it may take back. The message says why."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason, code="storage.no_change", http_status=409)


@dataclass(frozen=True, slots=True)
class FileChange:
    """A change of a file that can be taken back.

    Attributes:
        checkpoint_id: Names exactly this change.
        path: The file.
        file_existed: Whether the file was there before. If not, the undo removes it.
        changed_at: When the file was changed.
        has_known_chat: Whether the record says which conversation made the change.
    """

    checkpoint_id: str
    path: str
    file_existed: bool
    changed_at: datetime
    has_known_chat: bool


class CheckpointManager:
    """Disk-backed snapshot/restore buffer for file mutations.

    Attributes:
        owner: The saved id of the conversation whose changes this manager records and
            takes back, or None outside of a conversation.
    """

    def __init__(self, base_dir: Path):
        self.owner: str | None = None
        self._base = Path(base_dir)
        self._snaps_dir = self._base / "snapshots"
        self._index_path = self._base / "index.json"

    def _load_index(self) -> list[dict[str, Any]]:
        if not self._index_path.exists():
            return []
        try:
            data = json.loads(self._index_path.read_text(encoding="utf-8"))
            return data if isinstance(data, list) else []
        except Exception:
            return []

    def _save_index(self, index: list[dict[str, Any]]) -> None:
        atomic_write_json(self._index_path, index)

    def snapshot(self, path: str | Path, *, label: str = "") -> str | None:
        """Record the current state of ``path`` before it is mutated.

        Returns the checkpoint id, or ``None`` if the target is a directory (only
        files are snapshotted).
        """
        target = Path(path)
        if target.exists() and target.is_dir():
            return None

        self._snaps_dir.mkdir(parents=True, exist_ok=True)
        snap_id = uuid.uuid4().hex[:12]
        existed = target.exists() and target.is_file()
        content_ref: str | None = None
        if existed:
            snap_file = self._snaps_dir / f"{snap_id}.bin"
            snap_file.write_bytes(target.read_bytes())
            content_ref = snap_file.name

        record = {
            "id": snap_id,
            "path": str(target.resolve()),
            "existed": existed,
            "content_ref": content_ref,
            "label": label,
            "ts": datetime.now(UTC).isoformat(),
            "owner": self.owner,
        }
        with file_lock(self._index_path):
            self._save_index([*self._load_index(), record])
        return snap_id

    def note_result(self, path: str | Path) -> None:
        """Remember what the newest change of *path* left in the file.

        Call this right after the change, while the file is still held.

        Raises:
            OSError: If the file can't be read or the list can't be saved. The change can be
                taken back all the same.
        """
        file = Path(path).resolve()
        with file_lock(self._index_path):
            index = self._load_index()
            newest = next((item for item in reversed(index) if item["path"] == str(file)), None)
            if newest is not None:
                newest["result"] = _fingerprint(file)
                self._save_index(index)

    def find_change(self, path: str | Path | None = None) -> FileChange:
        """Return the change that an undo takes back: the newest one of this conversation.

        Args:
            path: Look only at this file. A change whose record names no conversation, as
                version 0.4.1 and before wrote them, counts only then.

        Raises:
            NoChangeError: If there is none, if its file has a newer change on top or isn't what
                the change left, or if its saved copy is gone. Only after a lost copy does the
                next call look for an older change.
        """
        file = None if path is None else str(Path(path).resolve())
        owners = {self.owner} if file is None else {self.owner, None}
        if not self._index_path.exists():
            raise NoChangeError(_explain_nothing([], file))
        with file_lock(self._index_path):
            index = self._load_index()
            usable = [record for record in index if not record.get("copy_lost")]
            for record in reversed(usable):
                if file in {None, record["path"]} and record.get("owner") in owners:
                    self._refuse_older(record, index)
                    _refuse_changed(record, index)
                    self._find_copy(record, index)
                    return FileChange(
                        checkpoint_id=record["id"],
                        path=record["path"],
                        file_existed=bool(record["existed"] and record["content_ref"]),
                        changed_at=datetime.fromisoformat(record["ts"]),
                        has_known_chat=record.get("owner") is not None,
                    )
        raise NoChangeError(_explain_nothing(usable, file))

    def take_back(self, change: FileChange) -> None:
        """Restore the file as it was before *change*, and consume its record.

        Raises:
            NoChangeError: If the record or its saved copy is gone, or if the file has a newer
                change on top or isn't what the change left. Nothing else is taken back instead.
            FileBusyError: If another call keeps changing the file.
            OSError: If the file can't be written. The record stays, so this can be repeated.
        """
        # The file first, as for a change, which holds it while it adds its record.
        with hold_files(Path(change.path)), file_lock(self._index_path):
            index = self._load_index()
            record = next((item for item in index if item["id"] == change.checkpoint_id), None)
            if record is None:
                raise NoChangeError(
                    f"Nothing was rolled back: the change of '{change.path}' was undone or "
                    "expired in the meantime."
                )
            self._refuse_older(record, index)
            _refuse_changed(record, index)
            copy = self._find_copy(record, index)
            place = index.index(record)
            # What a failure leaves is no result of a change, so the undo can be repeated.
            for item in index[place:]:
                if item["path"] == change.path:
                    item.pop("result", None)
            self._save_index(index)
            file = Path(change.path)
            if copy is None:
                file.unlink(missing_ok=True)
            else:
                file.parent.mkdir(parents=True, exist_ok=True)
                file.write_bytes(copy.read_bytes())
            # Newer records of the file have lost their copy, and this undoes their changes too.
            newer = [item for item in index[place + 1 :] if item["path"] != change.path]
            self._save_index(index[:place] + newer)
            if copy is not None:
                copy.unlink(missing_ok=True)

    def _find_copy(self, record: dict[str, Any], index: list[dict[str, Any]]) -> Path | None:
        """Return the saved copy of a change, or None if the file didn't exist before it.

        A record whose copy is gone stays, with a mark. Its chat goes on to older changes, and
        other chats still can't undo what is below it (BB-1073).
        """
        if not record["existed"] or not record["content_ref"]:
            return None
        copy: Path = self._snaps_dir / record["content_ref"]
        if copy.exists():
            return copy
        record["copy_lost"] = True
        self._save_index(index)
        raise NoChangeError(
            f"Nothing was rolled back: the saved copy of '{record['path']}' from before the "
            "change is gone, so the file was left as it is."
        )

    def _refuse_older(self, record: dict[str, Any], index: list[dict[str, Any]]) -> None:
        """Refuse to take back a change that has a newer one of the same file on top."""
        path, own = record["path"], {self.owner, None}
        given_up = [item for item in index if item.get("copy_lost") and item.get("owner") in own]
        newest = next(
            item
            for item in reversed(index)
            if item is record or (item["path"] == path and item not in given_up)
        )
        if newest is record:
            return
        lost = f"Nothing was rolled back: a newer change of '{path}' would be lost."
        if newest.get("owner") in own:
            raise NoChangeError(f"{lost} To undo that one first, name the file.")
        raise NoChangeError(f"{lost} Another chat made it, so undo it there first.")

    def rollback(self, path: str | Path | None = None) -> dict[str, Any]:
        """Take back the change that :meth:`find_change` returns, without a question.

        Raises:
            FileBusyError: If another call keeps changing the file.
        """
        try:
            change = self.find_change(path)
            self.take_back(change)
        except NoChangeError:
            return {"status": "no_checkpoint", "path": str(path) if path else None}
        return {"status": "restored" if change.file_existed else "removed", "path": change.path}

    def count(self) -> int:
        if not self._index_path.exists():
            return 0
        with file_lock(self._index_path):
            return len(self._load_index())

    def prune_old_snapshots(self, older_than_days: int = 30) -> int:
        """Remove checkpoint entries (and their snapshot files) older than ``older_than_days``.

        Entries are matched by the ``ts`` ISO timestamp written at snapshot time.
        Fresh entries and entries with unparseable timestamps are preserved.
        Returns the number of entries removed.
        """
        cutoff = datetime.now(UTC) - timedelta(days=older_than_days)
        removed = 0
        if not self._index_path.exists():
            return removed
        with file_lock(self._index_path):
            index = self._load_index()
            surviving = []
            for entry in index:
                try:
                    ts = datetime.fromisoformat(entry["ts"])
                    if ts < cutoff:
                        # Delete the snapshot file if present.
                        ref = entry.get("content_ref")
                        if ref:
                            snap_file = self._snaps_dir / ref
                            snap_file.unlink(missing_ok=True)
                        removed += 1
                        continue
                except Exception:
                    pass
                surviving.append(entry)
            if removed:
                self._save_index(surviving)
        return removed


def _refuse_changed(record: dict[str, Any], index: list[dict[str, Any]]) -> None:
    """Refuse an undo that would hit something else than what the change left."""
    path = record["path"]
    start, hint = (
        f"Nothing was rolled back: '{path}'",
        "To undo a change of another file, name that file.",
    )
    if os.path.normcase(Path(path).resolve()) != os.path.normcase(path):
        raise NoChangeError(f"{start} leads to another place now, through a link. {hint}")
    if not os.path.lexists(path):
        if record["existed"]:
            return  # Bringing the file back loses nothing.
        raise NoChangeError(f"{start} isn't there any more, so nothing had to be removed. {hint}")
    newest = next(item for item in reversed(index) if item["path"] == path)
    # Version 0.4.1 and before didn't note the result.
    if newest.get("result") is not None and newest["result"] != _fingerprint(Path(path)):
        raise NoChangeError(
            f"{start} has changed since then, and an undo would lose what is there now. {hint}"
        )


def _fingerprint(file: Path) -> str | None:
    """Return a value that tells what is in *file*, or None if it isn't a file."""
    if not file.is_file():
        return None
    with file.open("rb") as data:
        return hashlib.file_digest(data, "sha256").hexdigest()


def _explain_nothing(index: list[dict[str, Any]], file: str | None) -> str:
    """Say why a conversation can take back nothing, or nothing of the named *file*."""
    if file is None:
        advice = " To undo a change whose chat isn't known, name its file."
        has_unknown = any(record.get("owner") is None for record in index)
        nothing = "Nothing to roll back: this chat has no file change left to undo."
        return f"{nothing}{advice}" if has_unknown else nothing
    if any(record["path"] == file for record in index):
        return f"Nothing to roll back: another chat changed '{file}', so undo it there."
    return f"Nothing to roll back: this chat has no change of '{file}' left to undo."
