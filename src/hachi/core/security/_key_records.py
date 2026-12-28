"""The record of which stores hold a key: the last one, and those with an older copy.

A key can be in several stores, such as one saved over SSH and again at the desk. Only the
record knows about a copy in a store that can't be opened, so every save adds its store and
every delete removes its own.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Iterable

    from hachi.core.security._secret_store import SecretMetadata


def find_record(rows: Iterable[SecretMetadata], name: str) -> SecretMetadata | None:
    """Return the record of *name*, or None if there is none."""
    return next((row for row in rows if row.get("name") == name), None)


def list_stores(row: SecretMetadata | None) -> list[str]:
    """Return the stores that hold the key, with the one that it was last saved in first."""
    if row is None or "backend" not in row:
        return []
    return [row["backend"], *row.get("earlier", [])]


def add_store(row: SecretMetadata | None, saved: SecretMetadata) -> SecretMetadata:
    """Return *saved*, the record of a new save, with the other stores of the old *row*.

    A row without ``lists_every_store`` comes from a version that kept only the last store,
    so a copy that it doesn't list is possible.
    """
    earlier = [store for store in list_stores(row) if store != saved.get("backend")]
    is_complete = row is None or row.get("lists_every_store", False)
    return {**saved, "earlier": earlier, "lists_every_store": is_complete}


def remove_store(row: SecretMetadata | None, store: str) -> SecretMetadata | None:
    """Return *row* without *store*, or None if no other store holds the key."""
    left = [other for other in list_stores(row) if other != store]
    if row is None or not left:
        return None
    return {**row, "backend": left[0], "earlier": left[1:]}
