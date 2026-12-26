"""Say why a key that reads as missing may be saved after all."""

from __future__ import annotations

from hachi.core.security._key_records import find_record, list_stores
from hachi.core.security._key_store_errors import KeyStoreError
from hachi.core.security._secret_store import CompositeSecretStore, create_default_secret_store


def check_secret_readable(name: str) -> None:
    """Say why *name* can't be read, for a key that reads as missing.

    Raises:
        KeyStoreError: The store that the key was last saved in can't be opened.
    """
    store = create_default_secret_store()
    if isinstance(store, CompositeSecretStore):
        last = list_stores(find_record(store.list_metadata(), name))[:1]
        for backend, read in store.readers().items():
            if backend in last:
                read(name)


def find_closed_stores(name: str) -> list[KeyStoreError]:
    """Return why each closed store couldn't be searched for *name*, which no open one has."""
    store = create_default_secret_store()
    closed: list[KeyStoreError] = []
    if isinstance(store, CompositeSecretStore):
        for read in store.readers().values():
            try:
                read(name)
            except KeyStoreError as exc:
                closed.append(exc)
    return [exc for exc in closed if exc.may_hide_a_copy]
