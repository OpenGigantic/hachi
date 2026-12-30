"""Why a secret store couldn't save, read, or delete a key, in words for the user.

A message never holds a key, a passphrase, or a path. ``local_message`` may name a path,
for a surface that runs on the user's own computer.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, ClassVar

from hachi.core.errors import HachiError

if TYPE_CHECKING:
    from collections.abc import Sequence
    from pathlib import Path

_OPEN_THE_FILE = (
    "Set HACHI_SECRET_PASSPHRASE to the passphrase that opens it, and delete the key again."
)


class KeyStoreError(HachiError, RuntimeError):
    """A secret store couldn't do what was asked.

    Attributes:
        outcome: What became of the key, as a sentence that goes before the message.
        place: The store that refused, for a sentence about a copy in it.
        advice: How to delete that copy.
        may_hide_a_copy: Whether the store can hold a copy that no record lists.
    """

    outcome: ClassVar[str] = "The key wasn't saved."
    place: ClassVar[str] = "a store that Hachi can't open"
    advice: ClassVar[str] = "Delete the key again when Hachi can open it."
    may_hide_a_copy: ClassVar[bool] = False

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

    place = "the encrypted file"
    advice = _OPEN_THE_FILE
    may_hide_a_copy = True

    def __init__(self) -> None:
        super().__init__(
            "It's in the encrypted file. Set HACHI_SECRET_PASSPHRASE to the passphrase "
            "that you saved it with."
        )


class ClosedKeychainError(ClosedKeyStoreError):
    """The keychain is missing or locked, so nothing can be read from it."""

    place = "the keychain"
    advice = "Unlock it, and delete the key again."
    may_hide_a_copy = True

    def __init__(self) -> None:
        super().__init__("Hachi can't use the keychain that holds it. Unlock it and try again.")


class MissingKeychainError(ClosedKeychainError):
    """This session has no keychain, as on a server, so only a record can speak of a copy."""

    advice = "Hachi finds no keychain in this session. Delete the key again in one that has it."
    may_hide_a_copy = False


class UnusedKeychainError(KeyStoreError):
    """``HACHI_SECRET_STORE=dotenv`` keeps Hachi from opening the keychain."""

    place = "the keychain"
    advice = "Set HACHI_SECRET_STORE=keyring, and delete the key again."

    def __init__(self) -> None:
        super().__init__(
            "It's in the keychain, which HACHI_SECRET_STORE=dotenv turns off. "
            "Set HACHI_SECRET_STORE=keyring and delete it again."
        )


class KeyKeptError(KeyStoreError):
    """The keychain still holds a key after it was told to delete it."""

    place = "the keychain"
    advice = "Unlock it, and delete the key again."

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

    place = "the encrypted file"
    advice = _OPEN_THE_FILE
    may_hide_a_copy = True

    def __init__(self) -> None:
        super().__init__(
            "HACHI_SECRET_PASSPHRASE doesn't open the saved keys in the encrypted file. "
            "Set it to the passphrase that you saved them with."
        )


class KeyNotDeletedError(KeyStoreError):
    """The store that the key was last saved in still holds it after a delete."""

    outcome = "The key wasn't deleted."

    def __init__(self, reason: KeyStoreError) -> None:
        super().__init__(reason.detail)
        self._reason = reason

    @property
    def local_message(self) -> str:
        """Return the reason in the words for the computer that holds the files."""
        return self._reason.local_message


class KeyCopyLeftError(KeyStoreError):
    """The key was deleted, but another store holds an older copy, or may hold one.

    Attributes:
        is_certain: Whether a store surely holds a copy.
    """

    outcome = "The key was deleted."

    def __init__(self, held: Sequence[KeyStoreError], possible: Sequence[KeyStoreError]) -> None:
        sentences = [f"An older copy is still in {exc.place}. {exc.advice}" for exc in held]
        sentences += [
            f"An older copy may still be in {exc.place}. {exc.advice}" for exc in possible
        ]
        super().__init__(" ".join(sentences))
        self.is_certain = bool(held)


def _advise_without_keychain(env_file: str) -> str:
    return (
        "Hachi found no keychain that it can use on this computer. To keep keys in Hachi's own "
        f"file, add the line HACHI_SECRET_STORE=dotenv to {env_file} and start Hachi again. "
        "To keep them encrypted, set HACHI_SECRET_PASSPHRASE each time you start Hachi."
    )
