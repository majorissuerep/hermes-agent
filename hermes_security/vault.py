"""The key of one encrypted Hermes home: derivation, envelopes, and this process's unlocked keys.

Formats (unchanged from fork build 395a0c5af1, so its homes open):

- master key: 32 bytes, from scrypt(passphrase, salt) (v1 metadata) or unwrapped from a passphrase
  slot (v2, ``hermes_security.passphrase``). It is never written anywhere.
- purpose keys: HKDF-SHA256(master, info=``hermes/vault/v1/<purpose>``).
- envelope (whole files): ``HRMVAULT\\0 | 0x01 | nonce(12) | AES-256-GCM(ciphertext+tag)``, key
  ``file:<purpose>``, AAD ``hermes-vault|1|<purpose>|<path relative to the home>``, so a sealed file
  cannot be swapped for another file's ciphertext.

The unlocked key lives in this process only (and in a child it is handed to through a one-shot
pipe, ``hermes_security.handoff``). Unlocking disables core dumps so a crash cannot write it out.
"""

from __future__ import annotations

import base64
import json
import os
import secrets
import tempfile
import threading
from pathlib import Path

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.hkdf import HKDF
from cryptography.hazmat.primitives.kdf.scrypt import Scrypt

from hermes_security.detect import ENVELOPE_MAGIC, META_FILENAME, meta_problem, vault_home
from hermes_security.errors import LostKeysError, VaultIntegrityError, VaultLockedError

ENVELOPE_VERSION = 1
NONCE_BYTES = 12
KEY_BYTES = 32
SALT_BYTES = 32
VERIFIER_PLAINTEXT = b"hermes-vault-v1-verifier"
_ENVELOPE_PREFIX = len(ENVELOPE_MAGIC) + 1 + NONCE_BYTES
_META_LIMIT = 1024 * 1024


def b64e(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).decode("ascii")


def derive_root_key(passphrase: str | bytes, salt: bytes, n: int, r: int, p: int) -> bytes:
    secret = passphrase.encode("utf-8") if isinstance(passphrase, str) else passphrase
    return Scrypt(salt=salt, length=KEY_BYTES, n=n, r=r, p=p).derive(secret)


def derive_purpose_key(master_key: bytes, purpose: str) -> bytes:
    if not purpose or "\x00" in purpose:
        raise ValueError("A key purpose must be a non-empty text label")
    return HKDF(algorithm=hashes.SHA256(), length=KEY_BYTES, salt=None,
                info=("hermes/vault/v1/" + purpose).encode("utf-8")).derive(master_key)


def _verifier_key(root_key: bytes, salt: bytes) -> bytes:
    return HKDF(algorithm=hashes.SHA256(), length=KEY_BYTES, salt=salt,
                info=b"hermes/vault/v1/verifier").derive(root_key)


def check_verifier(root_key: bytes, salt: bytes, verifier: bytes) -> bool:
    nonce, ciphertext = verifier[:NONCE_BYTES], verifier[NONCE_BYTES:]
    try:
        plain = AESGCM(_verifier_key(root_key, salt)).decrypt(nonce, ciphertext, b"hermes-vault-verifier")
    except InvalidTag:
        return False
    return plain == VERIFIER_PLAINTEXT


def load_meta(home: Path) -> dict:
    """The key material of the encrypted home rooted at *home*; refuses missing or damaged metadata."""
    problem = meta_problem(home)
    if problem:
        raise LostKeysError(f"The key material of the encrypted home {home} cannot be used: {problem}")
    with open(home / META_FILENAME, "rb") as stream:
        raw = stream.read(_META_LIMIT + 1)
    if len(raw) > _META_LIMIT:
        raise VaultIntegrityError(f"The key material of {home} is too large")
    return json.loads(raw.decode("utf-8"))


def write_meta(home: Path, meta: dict) -> None:
    """Replace the key material atomically (temp file, fsync, rename, directory fsync)."""
    target = home / META_FILENAME
    fd, temp_name = tempfile.mkstemp(prefix=f".{META_FILENAME}.", dir=str(home))
    try:
        os.fchmod(fd, 0o600)
        with os.fdopen(fd, "wb") as stream:
            stream.write(json.dumps(meta).encode("utf-8"))
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temp_name, target)
    except BaseException:
        Path(temp_name).unlink(missing_ok=True)
        raise
    directory = os.open(home, os.O_RDONLY)
    try:
        os.fsync(directory)
    finally:
        os.close(directory)


class Vault:
    """The unlocked key of one encrypted home. Plaintext it produces exists only in this process."""

    def __init__(self, home: Path, master_key: bytes) -> None:
        self.home = Path(home).expanduser().resolve()
        self._key = bytes(master_key)
        self._purpose_keys: dict[str, bytes] = {}

    def __repr__(self) -> str:
        return f"<Vault home={str(self.home)!r}>"

    def __reduce__(self):
        raise TypeError("An unlocked vault cannot be pickled")

    @property
    def master_key(self) -> bytes:
        return self._key

    def derive_key(self, purpose: str) -> bytes:
        key = self._purpose_keys.get(purpose)
        if key is None:
            key = self._purpose_keys[purpose] = derive_purpose_key(self._key, purpose)
        return key

    def relpath(self, path: Path | str) -> str:
        """*path* relative to the home, as bound into every envelope's AAD."""
        resolved = Path(path).expanduser().resolve(strict=False)
        try:
            return resolved.relative_to(self.home).as_posix()
        except ValueError:
            raise ValueError(f"{path} is outside the encrypted home {self.home}") from None

    def seal(self, plaintext: bytes, *, purpose: str, relpath: str) -> bytes:
        nonce = secrets.token_bytes(NONCE_BYTES)
        aad = f"hermes-vault|{ENVELOPE_VERSION}|{purpose}|{relpath}".encode()
        return ENVELOPE_MAGIC + bytes((ENVELOPE_VERSION,)) + nonce + AESGCM(self.derive_key("file:" + purpose)).encrypt(
            nonce, plaintext, aad)

    def open(self, envelope: bytes, *, purposes: tuple[str, ...], relpath: str) -> bytes:
        """Authenticate and decrypt *envelope*, trying each of *purposes* (a wrong one fails safely)."""
        if len(envelope) < _ENVELOPE_PREFIX + 16 or not envelope.startswith(ENVELOPE_MAGIC):
            raise VaultIntegrityError(f"{relpath} is not an encrypted Hermes file")
        if envelope[len(ENVELOPE_MAGIC)] != ENVELOPE_VERSION:
            raise VaultIntegrityError(f"{relpath} uses an unknown encryption format version")
        nonce = envelope[len(ENVELOPE_MAGIC) + 1:_ENVELOPE_PREFIX]
        for purpose in purposes:
            aad = f"hermes-vault|{ENVELOPE_VERSION}|{purpose}|{relpath}".encode()
            try:
                return AESGCM(self.derive_key("file:" + purpose)).decrypt(nonce, envelope[_ENVELOPE_PREFIX:], aad)
            except InvalidTag:
                continue
        raise VaultIntegrityError(f"{relpath} failed authentication: it is damaged or belongs elsewhere")


_VAULTS: dict[Path, Vault] = {}
_LOCK = threading.Lock()


def _no_core_dumps() -> None:
    """A core dump of this process would hold the key; a crash must not write one."""
    try:
        import resource
    except ImportError:  # not POSIX
        return
    resource.setrlimit(resource.RLIMIT_CORE, (0, 0))


def _publish(home: Path, key: bytes) -> Vault:
    _no_core_dumps()
    with _LOCK:
        cached = _VAULTS.get(home)
        if cached is not None:
            if not secrets.compare_digest(cached.master_key, key):
                raise VaultIntegrityError("A different key is already unlocked for this home")
            return cached
        vault = _VAULTS[home] = Vault(home, key)
        return vault


def unlock(home: Path | str, passphrase: str | bytes) -> Vault:
    """Open the encrypted home rooted at *home* with *passphrase* (raises ``WrongPassphraseError``).

    v1 key material (fork builds before the passphrase slot) is rewritten as v2 on its first unlock,
    atomically: an interruption leaves the v1 file, which opens as before."""
    from hermes_security.passphrase import unlock_master_key, upgraded_to_v2

    home = Path(home).expanduser().resolve()
    meta = load_meta(home)
    key = unlock_master_key(meta, passphrase)
    if meta["version"] == 1:
        try:
            write_meta(home, upgraded_to_v2(meta, key, passphrase))
        except OSError as exc:
            raise VaultIntegrityError(f"its key material could not be upgraded ({exc.strerror or exc})") from exc
    return _publish(home, key)


def adopt_key(home: Path | str, key: bytes) -> Vault:
    """Accept a master key handed over by a parent, after proving it against the verifier."""
    from hermes_security.passphrase import verify_master_key

    home = Path(home).expanduser().resolve()
    verify_master_key(load_meta(home), key)
    return _publish(home, key)


def unlocked_for(path: Path | str) -> Vault | None:
    """The unlocked vault whose home holds *path*, if any."""
    owner = vault_home(path)
    if owner is None:
        return None
    with _LOCK:
        return _VAULTS.get(owner)


def require_unlocked(path: Path | str) -> Vault:
    """The vault for *path*, which must lie in an encrypted home; raise when it is locked."""
    owner = vault_home(path)
    if owner is None:
        raise ValueError(f"{path} is not in an encrypted home")
    with _LOCK:
        vault = _VAULTS.get(owner)
    if vault is None:
        raise VaultLockedError(f"The encrypted home {owner} is locked in this process")
    return vault


def new_key_material(passphrase: str | bytes) -> tuple[dict, bytes]:
    """Fresh key material for a home that becomes encrypted: a random master key wrapped by
    *passphrase* in a v2 slot (the old fork's format), and the master key itself."""
    from hermes_security.passphrase import METADATA_V2, authenticate_metadata, wrap_master_key

    if not passphrase:
        raise ValueError("An encrypted home needs a non-empty passphrase")
    key, salt = secrets.token_bytes(KEY_BYTES), secrets.token_bytes(SALT_BYTES)
    meta = {"version": METADATA_V2, "salt": b64e(salt), "verifier": b64e(make_verifier(key, salt))}
    meta["passphrase"] = wrap_master_key(meta, key, passphrase)
    return authenticate_metadata(meta, key), key


def make_verifier(root_key: bytes, salt: bytes) -> bytes:
    nonce = secrets.token_bytes(NONCE_BYTES)
    return nonce + AESGCM(_verifier_key(root_key, salt)).encrypt(nonce, VERIFIER_PLAINTEXT, b"hermes-vault-verifier")


def adopt_new_home(home: Path | str, meta: dict, key: bytes) -> Vault:
    """Write freshly made key material into *home* and hold its key in this process."""
    from hermes_security.passphrase import verify_master_key

    home = Path(home).expanduser().resolve()
    verify_master_key(meta, key)
    write_meta(home, meta)
    return _publish(home, key)


def forget(home: Path | str) -> None:
    """Drop this process's key for *home* (a home that was just decrypted has none any more)."""
    with _LOCK:
        _VAULTS.pop(Path(home).expanduser().resolve(), None)


def record_meta(vault: Vault, **fields: object) -> None:
    """Add *fields* to the home's key material, keeping v2 metadata authenticated."""
    from hermes_security.passphrase import authenticate_metadata, verify_master_key

    meta = load_meta(vault.home)
    verify_master_key(meta, vault.master_key)
    meta.update(fields)
    write_meta(vault.home, authenticate_metadata(meta, vault.master_key))


def forget_all() -> None:
    """Drop every unlocked key of this process."""
    with _LOCK:
        _VAULTS.clear()
