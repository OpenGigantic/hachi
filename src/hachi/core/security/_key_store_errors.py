"""Why a secret store couldn't save, read, or delete a key, in words for the user.

A message never holds a key, a passphrase, or a path. ``local_message`` may name a path,
for a surface that runs on the user's own computer.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from hachi.core.errors import HachiError

if TYPE_CHECKING:
    from pathlib import Path


class KeyStoreError(HachiError, RuntimeError):
    """A secret store couldn't do what was asked."""

    def __init__(self, message: str) -> None:
        super().__init__(message, code="key_store_unusable", http_status=400)

    @property
    def local_message(self) -> str:
        """Return the message for the computer that holds the files."""
        return self.detail


class ClosedKeyStoreError(KeyStoreError):
    """The store can't be opened: no keychain, or no passphrase that fits."""


class NoKeyStoreError(ClosedKeyStoreError):
    """There is no keychain and no passphrase, so Hachi has nowhere to keep a key."""

    def __init__(self, env_file: Path) -> None:
        super().__init__(_advise_without_keychain("the .env file in Hachi's config folder"))
        self._env_file = env_file

    @property
    def local_message(self) -> str:
        """Return the advice with the full path of the ``.env`` file."""
        return _advise_without_keychain(str(self._env_file))


class LockedFileError(ClosedKeyStoreError):
    """The encrypted file holds keys, and there is no passphrase."""

    def __init__(self) -> None:
        super().__init__(
            "It's in the encrypted file. Set HACHI_SECRET_PASSPHRASE to the passphrase "
            "that you saved it with."
        )


class ClosedKeychainError(ClosedKeyStoreError):
    """The keychain is missing or locked, so nothing can be read from it."""

    def __init__(self) -> None:
        super().__init__("Hachi can't use the keychain that holds it. Unlock it and try again.")


class KeyKeptError(KeyStoreError):
    """The keychain still holds a key after it was told to delete it."""

    def __init__(self) -> None:
        super().__init__("The keychain still holds it. Unlock it and try again.")


class KeyInEnvFileError(KeyStoreError):
    """The key is in Hachi's ``.env`` file, which isn't the store in use."""

    def __init__(self) -> None:
        super().__init__(
            "It's in Hachi's .env file. Set HACHI_SECRET_STORE=dotenv and delete it again."
        )


class WrongPassphraseError(ClosedKeyStoreError):
    """``HACHI_SECRET_PASSPHRASE`` doesn't decrypt the saved keys."""

    def __init__(self) -> None:
        super().__init__(
            "HACHI_SECRET_PASSPHRASE doesn't open the saved keys. "
            "Set it to the passphrase that you saved them with."
        )


def _advise_without_keychain(env_file: str) -> str:
    return (
        "Hachi found no keychain that it can use on this computer. To keep keys in Hachi's own "
        f"file, add the line HACHI_SECRET_STORE=dotenv to {env_file} and start Hachi again. "
        "To keep them encrypted, set HACHI_SECRET_PASSPHRASE each time you start Hachi."
    )
