"""Delete a key from every store, and tell a failed delete from a store that isn't used."""

from __future__ import annotations

from contextlib import contextmanager
from typing import TYPE_CHECKING

from keyring.errors import KeyringError

from hachi.core.security._key_store_errors import (
    ClosedKeychainError,
    ClosedKeyStoreError,
    KeyInEnvFileError,
)

if TYPE_CHECKING:
    from collections.abc import Iterator

    from hachi.core.security._secret_store import SecretStore


def delete_from_stores(name: str, stores: dict[str, SecretStore], saved_in: str | None) -> None:
    """Delete *name* from each of *stores*, which are keyed by the backend that they record.

    A store that can't be opened counts as a failure only if the key was last saved there.
    The other store is often closed for good reason: a computer with a keychain needs no
    passphrase, and a server has no keychain.

    Args:
        name: The name of the key.
        stores: Each store that may hold it.
        saved_in: The backend that the key was last saved in, or None if there is no record.

    Raises:
        KeyStoreError: A store that holds, or may hold, the key didn't delete it.
    """
    if saved_in == "dotenv":
        raise KeyInEnvFileError
    # The store that holds the key goes first, so a failure leaves its record in place.
    for backend in sorted(stores, key=lambda backend: backend != saved_in):
        try:
            stores[backend].delete(name)
        except ClosedKeyStoreError:
            if backend == saved_in:
                raise


@contextmanager
def explaining_keychain_refusals() -> Iterator[None]:
    """Turn an error of the keychain into a keychain that can't be used.

    Only a read raises here, because the delete itself ignores what the keychain answers.
    """
    try:
        yield
    except KeyringError as exc:
        raise ClosedKeychainError from exc
