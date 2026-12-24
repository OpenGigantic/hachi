"""Delete a key from every store, and say which one still holds a copy or may hold one."""

from __future__ import annotations

from contextlib import contextmanager
from typing import TYPE_CHECKING

import keyring
from keyring.backends import null
from keyring.errors import KeyringError, NoKeyringError

from hachi.core.security._key_records import list_stores
from hachi.core.security._key_store_errors import (
    ClosedKeychainError,
    KeyCopyLeftError,
    KeyInEnvFileError,
    KeyKeptError,
    KeyNotDeletedError,
    KeyStoreError,
    MissingKeychainError,
)

if TYPE_CHECKING:
    from collections.abc import Callable, Iterable, Iterator, Mapping

    from hachi.core.security._secret_store import SecretMetadata, SecretStore


def delete_from_stores(
    name: str, deletions: Mapping[str, Callable[[str], None]], row: SecretMetadata | None
) -> None:
    """Delete *name* from every store, also when one of them refuses.

    A closed store matters only if the record lists it, or if the record comes from a version
    that kept no list. Otherwise it is closed for good reason: a computer with a keychain needs
    no passphrase, and a server has no keychain.

    Args:
        name: The name of the key.
        deletions: What deletes the key from each store, by the name that a record gives it.
        row: The record of the key, or None if there is none.

    Raises:
        KeyNotDeletedError: The store that the key was last saved in didn't delete it.
        KeyCopyLeftError: Another store still holds a copy, or may hold one.
    """
    listed = list_stores(row)
    refusals: dict[str, KeyStoreError] = {}
    # The last store goes first, so an unexpected error doesn't come from another one.
    for store in sorted(deletions, key=lambda store: store not in listed[:1]):
        try:
            deletions[store](name)
        except KeyStoreError as exc:
            refusals[store] = exc

    for store in listed[:1]:
        if store in refusals:
            raise KeyNotDeletedError(refusals[store]) from refusals[store]
    held = [
        exc for store, exc in refusals.items() if store in listed or isinstance(exc, KeyKeptError)
    ]
    is_unlisted_copy_possible = row is not None and not row.get("lists_every_store", False)
    possible = [
        exc
        for exc in refusals.values()
        if is_unlisted_copy_possible and exc not in held and exc.may_hide_a_copy
    ]
    if held or possible:
        raise KeyCopyLeftError(held, possible)


def delete_each(names: Iterable[str], delete: Callable[[str], None]) -> None:
    """Call *delete* for every one of *names*, and raise what went wrong only after the last.

    Raises:
        KeyStoreError: A key wasn't deleted, or a copy of one is left.
    """
    refusals: list[Exception] = []
    for name in names:
        try:
            delete(name)
        except Exception as exc:  # noqa: BLE001 - raised below, when the others are deleted
            refusals.append(exc)
    if refusals:
        raise min(refusals, key=lambda exc: isinstance(exc, KeyCopyLeftError))


def delete_env_copy(name: str, env_file: SecretStore, row: SecretMetadata | None) -> None:
    """Delete *name* from Hachi's ``.env`` file while another store is in use.

    Raises:
        KeyInEnvFileError: The key was last saved in that file, so its setting has to be on.
    """
    if list_stores(row)[:1] == ["dotenv"] and env_file.get(name) is not None:
        raise KeyInEnvFileError
    env_file.delete(name)


@contextmanager
def explaining_keychain_refusals() -> Iterator[None]:
    """Turn an error of the keychain into a keychain that can't be used.

    Only a read raises here, because the delete itself ignores what the keychain answers.
    """
    if isinstance(keyring.get_keyring(), null.Keyring):  # It answers that no key is saved.
        raise MissingKeychainError
    try:
        yield
    except NoKeyringError as exc:
        raise MissingKeychainError from exc
    except KeyringError as exc:
        raise ClosedKeychainError from exc
