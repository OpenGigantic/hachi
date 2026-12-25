"""Put the files that are attached to a message into the text that the model reads."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path

from hachi.core.security import truncate_guarded
from hachi.core.sessions import ATTACHED_FILE
from hachi.core.storage import FileMeta, FileMetaStore, LocalStorageProvider, is_picture

# The most text that all files of one message bring in together: about 8,000 tokens, a third
# of the history at which older messages are summarized. The model can read on with a tool.
MAX_ATTACHED_CHARS = 32_000
_MAX_FILES = 5
# Room for what surrounds the text of one file: its name, its label, and the note on a cut.
_FRAME_CHARS = 1_500


@dataclass(frozen=True, slots=True)
class _Attached:
    """A file of the message, with its labeled text, which is empty if it has none."""

    meta: FileMeta
    path: Path
    text: str

    @property
    def name(self) -> str:
        """The file's name on one line, so it can't add lines above the label."""
        return " ".join(self.meta.name.split())


def add_attached_files(
    prompt: str, file_ids: Sequence[str], max_chars: int, caller_hash: str | None = None
) -> str:
    """Return a message with its attached files below what the person wrote.

    A file whose text can't be read is named with the reason. Ids of files that no longer
    exist, or that belong to another caller, are left out.

    Args:
        prompt: What the person wrote.
        file_ids: The attached files, in the order in which they were attached.
        max_chars: The most characters the whole message may have.
        caller_hash: The digest of the caller's token, or None without authentication.
    """
    attached = _find_files(file_ids, caller_hash)
    if not attached:
        return prompt
    written = prompt.rstrip()
    shown = attached[:_MAX_FILES]
    room = max_chars - len(written) - _FRAME_CHARS * len(attached)
    budget = max(0, min(room, MAX_ATTACHED_CHARS))
    shares = _share_out([len(file.text) for file in shown], budget)
    blocks = [_describe(file, share) for file, share in zip(shown, shares, strict=True)]
    blocks += [_describe_left_out(file) for file in attached[_MAX_FILES:]]
    return "\n\n".join([written, *blocks])


def _find_files(file_ids: Sequence[str], caller_hash: str | None) -> list[_Attached]:
    from hachi.core.config import get_hachi_paths

    paths = get_hachi_paths()
    store = FileMetaStore(paths.files_db, defer_init=True)
    storage = LocalStorageProvider(paths.blobs_dir)
    accessible = store.get_accessible_many(list(file_ids), caller_hash)
    found = [accessible[file_id] for file_id in file_ids if file_id in accessible]
    return [
        _Attached(meta, paths.blobs_dir / meta.file_id, _read_saved_text(storage, meta))
        for meta in found
    ]


def _read_saved_text(storage: LocalStorageProvider, meta: FileMeta) -> str:
    if meta.extracted_text_ref is None:
        return ""
    try:
        with storage.open(meta.extracted_text_ref) as saved:
            return saved.read().decode("utf-8", errors="replace")
    except FileNotFoundError:
        return ""


def _share_out(lengths: Sequence[int], budget: int) -> list[int]:
    """Give each text the same share, and what short ones leave over to the longer ones."""
    shares = [0] * len(lengths)
    shortest_first = sorted(range(len(lengths)), key=lengths.__getitem__)
    for waiting, index in zip(range(len(lengths), 0, -1), shortest_first, strict=True):
        shares[index] = min(lengths[index], budget // waiting)
        budget -= shares[index]
    return shares


# The text below is written for the model.
# prose: off
def _describe(file: _Attached, share: int) -> str:
    if file.text:
        return f"{ATTACHED_FILE}{file.name}]\n{_cut(file, share)}"
    if is_picture(file.meta.media_type):
        return f"[Attached image: {file.name}]\n(Use the view_image tool with path: {file.path})"
    reason = file.meta.problem or "Its text could not be read."
    return (
        f"{ATTACHED_FILE}{file.name}]\n"
        f"(Hachi could not read this file: {reason} "
        "Tell the user this, and do not guess what the file says.)"
    )


def _cut(file: _Attached, share: int) -> str:
    shown = truncate_guarded(file.text, share)
    if shown == file.text:
        return shown
    return (
        f"{shown}\n"
        '(To read the rest, call use_tools with group "files", then read_attachment with '
        f'file_id "{file.meta.file_id}" and offset {share}.)'
    )


def _describe_left_out(file: _Attached) -> str:
    return (
        f"{ATTACHED_FILE}{file.name}]\n"
        f"(Hachi left this file out: a message can bring {_MAX_FILES} files. Tell the user.)"
    )


# prose: on
