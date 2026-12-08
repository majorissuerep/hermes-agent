"""Encryption-at-rest failures. Every one is fatal for the operation that met it: never fall back."""

from __future__ import annotations


class VaultError(RuntimeError):
    """Base class for encrypted-home failures."""


class VaultLockedError(VaultError):
    """The home is encrypted and this process holds no key for it."""


class WrongPassphraseError(VaultError):
    """The supplied passphrase (or handed-over key) does not open this home."""


class PlaintextStateError(VaultError):
    """A file that an encrypted home keeps sealed is plaintext on disk."""


class VaultIntegrityError(VaultError):
    """Ciphertext or key material was damaged, substituted or opened for the wrong file."""


class LostKeysError(VaultError):
    """The home holds ciphertext but its key material (``.hermes-vault``) is missing or unusable."""
