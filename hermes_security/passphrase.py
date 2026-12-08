"""Opening a home's key material with a passphrase (ported from fork build 395a0c5af1).

Two metadata versions exist on disk. v1: the master key IS scrypt(passphrase, salt), proven by an
AES-GCM verifier. v2: a passphrase slot wraps a master key (so the passphrase can change without
re-encrypting data) and an HMAC under the master key authenticates the whole metadata. Both open
to the same kind of 32-byte master key; encrypted files do not depend on the metadata version.
v1 metadata is rewritten as v2 the first time its passphrase opens it (:func:`upgraded_to_v2`), so
everything recorded in it from then on is authenticated.
"""

from __future__ import annotations

import base64
import hmac
import json

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from hermes_security.errors import VaultIntegrityError, WrongPassphraseError

METADATA_V2 = 2
_WRAP_AAD = b"hermes-vault-passphrase-wrap-v2|"


def _decode(value, size=None) -> bytes:
    try:
        if not isinstance(value, str) or len(value) > 4096:
            raise ValueError("invalid encoded value")
        raw = base64.b64decode(value.encode("ascii"), altchars=b"-_", validate=True)
        if size is not None and len(raw) != size:
            raise ValueError("invalid length")
        return raw
    except (ValueError, UnicodeError) as exc:
        raise VaultIntegrityError("The key material of this home is damaged (bad encoding)") from exc


def canonical(meta: dict) -> bytes:
    return json.dumps(meta, sort_keys=True, separators=(",", ":"), ensure_ascii=True).encode("ascii")


def _kdf_parameter(slot: dict, name: str) -> int:
    value = slot.get(name)
    if type(value) is not int:
        raise VaultIntegrityError("The key material of this home has malformed KDF parameters")
    return value


def _kdf(slot: dict) -> tuple[bytes, int, int, int]:
    from hermes_security import vault

    n, r, p = (_kdf_parameter(slot, name) for name in ("kdf_n", "kdf_r", "kdf_p"))
    if (slot.get("kdf") != "scrypt"
            or not 2 <= n <= 2 ** 18 or n & (n - 1) or not 1 <= r <= 16 or not 1 <= p <= 4
            or 128 * n * r > 256 * 1024 ** 2 or n * r * p > 2 ** 22):
        raise VaultIntegrityError("The key material of this home asks for unsupported or excessive KDF parameters")
    return _decode(slot.get("salt"), vault.SALT_BYTES), n, r, p


def _proof(meta: dict, key: bytes) -> None:
    from hermes_security import vault

    salt, verifier = _decode(meta.get("salt"), 32), _decode(meta.get("verifier"))
    if len(key) != 32 or len(verifier) != 12 + len(vault.VERIFIER_PLAINTEXT) + 16:
        raise VaultIntegrityError("The key material of this home is damaged (bad verifier)")
    if not vault.check_verifier(key, salt, verifier):
        raise WrongPassphraseError("The key does not open this home")


def authenticate_metadata(meta: dict, key: bytes) -> dict:
    """*meta* with its v2 ``authentication`` tag recomputed (v1 metadata carries none)."""
    from hermes_security import vault

    result = {name: value for name, value in meta.items() if name != "authentication"}
    if result.get("version") == METADATA_V2:
        tag = hmac.digest(vault.derive_purpose_key(key, "metadata-auth"), canonical(result), "sha256")
        result["authentication"] = vault.b64e(tag)
    return result


def verify_master_key(meta: dict, key: bytes) -> None:
    """Raise unless *key* is this home's master key and the metadata is intact."""
    if not isinstance(meta, dict) or meta.get("version") not in (1, METADATA_V2):
        raise VaultIntegrityError("The key material of this home has an unsupported version")
    _proof(meta, key)
    if meta["version"] == METADATA_V2:
        slot = meta.get("passphrase")
        if not isinstance(slot, dict):
            raise VaultIntegrityError("The key material of this home has no passphrase slot")
        _kdf(slot)
        _decode(slot.get("nonce"), 12)
        _decode(slot.get("sealed"), 48)
        expected = authenticate_metadata(meta, key)["authentication"]
        if not hmac.compare_digest(_decode(meta.get("authentication"), 32), _decode(expected, 32)):
            raise VaultIntegrityError("The key material of this home failed authentication")
    elif "passphrase" in meta or "authentication" in meta:
        raise VaultIntegrityError("The key material of this home was downgraded")


def _aad(meta: dict, slot: dict) -> bytes:
    params = {name: value for name, value in slot.items() if name not in ("sealed", "nonce")}
    return _WRAP_AAD + canonical({"version": 2, "salt": meta.get("salt"), "verifier": meta.get("verifier"),
                                  "passphrase": params})


SCRYPT_N, SCRYPT_R, SCRYPT_P = 2 ** 15, 8, 1  # the old fork's parameters


def wrap_master_key(meta: dict, key: bytes, passphrase: str | bytes) -> dict:
    """A v2 passphrase slot of *meta* (which already holds ``salt`` and ``verifier``) that
    *passphrase* unwraps to *key*."""
    import secrets

    from hermes_security import vault

    slot = {"kdf": "scrypt", "kdf_n": SCRYPT_N, "kdf_r": SCRYPT_R, "kdf_p": SCRYPT_P,
            "salt": vault.b64e(secrets.token_bytes(vault.SALT_BYTES))}
    salt, n, r, p = _kdf(slot)
    nonce = secrets.token_bytes(12)
    sealed = AESGCM(vault.derive_root_key(passphrase, salt, n, r, p)).encrypt(nonce, key, _aad(meta, slot))
    return {**slot, "nonce": vault.b64e(nonce), "sealed": vault.b64e(sealed)}


def unlock_master_key(meta: dict, passphrase: str | bytes) -> bytes:
    """The master key *passphrase* opens, or :class:`WrongPassphraseError`."""
    from hermes_security import vault

    if not isinstance(meta, dict) or meta.get("version") not in (1, METADATA_V2):
        raise VaultIntegrityError("The key material of this home has an unsupported version")
    slot = meta if meta["version"] == 1 else meta.get("passphrase")
    if not isinstance(slot, dict):
        raise VaultIntegrityError("The key material of this home has no passphrase slot")
    salt, n, r, p = _kdf(slot)
    derived = vault.derive_root_key(passphrase, salt, n, r, p)
    if meta["version"] == 1:
        key = derived
    else:
        try:
            key = AESGCM(derived).decrypt(_decode(slot.get("nonce"), 12), _decode(slot.get("sealed"), 48),
                                          _aad(meta, slot))
        except InvalidTag as exc:
            raise WrongPassphraseError("The passphrase does not open this home") from exc
    try:
        verify_master_key(meta, key)
    except WrongPassphraseError as exc:
        raise WrongPassphraseError("The passphrase does not open this home") from exc
    return key


# v1 fields that v2 replaces, and a v1 settings marker nothing ever authenticated (see upgraded_to_v2).
_V1_ONLY = frozenset({"version", "salt", "verifier", "kdf", "kdf_n", "kdf_r", "kdf_p", "settings_lineage"})


def upgraded_to_v2(meta: dict, key: bytes, passphrase: str | bytes) -> dict:
    """The v1 key material *meta* rewritten as v2 for the same *passphrase* and master *key*: what fork
    build 395a0c5af1 wrote when a v1 passphrase changed (a fresh verifier salt, so the v1 KDF salt is
    gone, and a passphrase slot wrapping the unchanged master key), so every encrypted file still opens.

    v1 carries no authentication, so a ``settings_lineage`` found in it cannot be told from a forged one
    and is not carried over: the next finished settings upgrade records it again, authenticated."""
    import secrets

    from hermes_security import vault

    if meta.get("version") != 1:
        raise ValueError("only v1 key material is upgraded")
    salt = secrets.token_bytes(vault.SALT_BYTES)
    upgraded = {name: value for name, value in meta.items() if name not in _V1_ONLY}
    upgraded.update(version=METADATA_V2, salt=vault.b64e(salt), verifier=vault.b64e(vault.make_verifier(key, salt)))
    upgraded["passphrase"] = wrap_master_key(upgraded, key, passphrase)
    upgraded = authenticate_metadata(upgraded, key)
    if not hmac.compare_digest(unlock_master_key(upgraded, passphrase), key):
        raise VaultIntegrityError("The upgraded key material does not open to the same key")
    return upgraded
